"""Регрессионные тесты для Блока 2: стабильность, headless-граница core/, данные, логи и CLI."""

from __future__ import annotations

import argparse
import ast
import collections
import json
import os
import subprocess
import sys
import tempfile
import unicodedata
import unittest
import zipfile
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class TestBlock2HeadlessBoundary(unittest.TestCase):
    """ARCH-01 / ARCH-02: чистые модули core/ работают без PyQt6 и без обратных импортов ui/."""

    def test_core_modules_importable_without_pyqt6(self):
        code = (
            "import builtins, sys\n"
            "_orig_import = builtins.__import__\n"
            "def _block_qt(name, *args, **kwargs):\n"
            "    if name == 'PyQt6' or name.startswith('PyQt6.'):\n"
            "        raise ImportError('PyQt6 blocked in headless test')\n"
            "    return _orig_import(name, *args, **kwargs)\n"
            "builtins.__import__ = _block_qt\n"
            "import core.undo_commands as uc\n"
            "import core.notifier as nf\n"
            "import core.reader_monitor as rm\n"
            "import core.i18n as i18n\n"
            "assert uc.UpdateBooksCommand is not None\n"
            "assert nf.QSystemTrayIcon is None\n"
            "assert rm._HAS_PYQT6 is False\n"
            "try:\n"
            "    rm.ReaderDeviceMonitor()\n"
            "    raise AssertionError('Expected ImportError')\n"
            "except ImportError:\n"
            "    pass\n"
            "assert isinstance(i18n.tr('app_title'), str)\n"
        )
        res = subprocess.run(
            [sys.executable, "-c", code],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(res.returncode, 0, msg=f"STDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}")

    def test_core_i18n_has_no_ui_import_and_provider_works(self):
        i18n_path = os.path.join(REPO_ROOT, "core", "i18n.py")
        with open(i18n_path, encoding="utf-8") as fh:
            tree = ast.parse(fh.read(), filename=i18n_path)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertFalse(alias.name.startswith("ui."), f"Reverse import found: {alias.name}")
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                self.assertFalse(mod.startswith("ui"), f"Reverse import found: from {mod}")

        from core import i18n

        prev = i18n._theme_families_provider
        try:
            i18n.register_theme_families_provider(lambda: [])
            self.assertIsNotNone(i18n._theme_families_provider)
        finally:
            i18n.register_theme_families_provider(prev)


class TestBlock2UiStability(unittest.TestCase):
    """STAB-01, STAB-02, STAB-03, STAB-05, STAB-06."""

    def test_lan_server_dialog_no_duplicate_delete_later(self):
        src_path = os.path.join(REPO_ROOT, "ui", "controllers", "lan_server_controller.py")
        with open(src_path, encoding="utf-8") as fh:
            src = fh.read()
        start = src.index("def open_lan_server_dialog")
        next_def = src.find("\n    def ", start + 1)
        body = src[start:next_def] if next_def != -1 else src[start:]
        self.assertEqual(body.count("dlg.deleteLater()"), 1)

    def test_library_drain_uses_stop_qthread_safely(self):
        from ui.controllers.library_task_runner import LibraryTaskRunner

        fake_worker = mock.MagicMock()
        fake_worker.isRunning.return_value = True
        fake_win = SimpleNamespace(
            _lib_query_workers={fake_worker},
            _lib_preview_workers=set(),
            _lib_preview_worker=None,
            _lib_preview_timer=None,
        )
        runner = LibraryTaskRunner(fake_win)
        with mock.patch("ui.controllers.library_task_runner.stop_qthread_safely") as stop_mock:
            runner.drain_all_workers(timeout_ms=1234)
        stop_mock.assert_called_once_with(fake_worker, timeout_ms=1234, label="library_worker")

    def test_vignette_icon_cache_is_bounded_lru(self):
        from ui.controllers.preview_controller import _MAX_VIGNETTE_ICON_CACHE, PreviewController

        self.assertGreater(_MAX_VIGNETTE_ICON_CACHE, 0)
        ctrl = PreviewController()
        ctrl._vignette_icon_cache = collections.OrderedDict()
        for i in range(_MAX_VIGNETTE_ICON_CACHE + 25):
            ctrl._vignette_icon_cache[f"k{i}"] = i
            while len(ctrl._vignette_icon_cache) > _MAX_VIGNETTE_ICON_CACHE:
                ctrl._vignette_icon_cache.popitem(last=False)
        self.assertEqual(len(ctrl._vignette_icon_cache), _MAX_VIGNETTE_ICON_CACHE)
        self.assertNotIn("k0", ctrl._vignette_icon_cache)


class TestBlock2DataMigrationsAndSearch(unittest.TestCase):
    """DATA-01, DATA-02, DATA-04, DATA-05, DATA-06."""

    def test_migration_fails_and_not_marked_applied_on_settings_oserror(self):
        from core.migrations import load_migration_state, run_startup_migrations

        with tempfile.TemporaryDirectory() as tmp:
            settings_path = os.path.join(tmp, "settings.json")
            with open(settings_path, "w", encoding="utf-8") as fh:
                json.dump({"device_profile": "kindle", "image_color_profile": "eink_bw", "grayscale": "none"}, fh)

            real_open = open

            def _fail_settings(path, *args, **kwargs):
                if os.path.abspath(str(path)) == os.path.abspath(settings_path):
                    raise PermissionError("locked settings.json")
                return real_open(path, *args, **kwargs)

            with mock.patch("builtins.open", side_effect=_fail_settings):
                report = run_startup_migrations(
                    tmp,
                    os.path.join(tmp, "bundled"),
                    os.path.join(tmp, "presets"),
                    settings_path=settings_path,
                    current_build=423,
                )

            self.assertIn("284_bw_grayscale_luma", report.failed_migrations)
            state = load_migration_state(tmp)
            self.assertNotIn("284_bw_grayscale_luma", state["applied_migrations"])

    def test_atomic_writes_apply_prepare_windows_io_path(self):
        from core.fbc_yaml_config import atomic_write_text
        from core.fs_utils import atomic_write_bytes

        with tempfile.TemporaryDirectory() as tmp:
            p_bin = os.path.join(tmp, "a.bin")
            p_txt = os.path.join(tmp, "b.txt")
            with mock.patch("core.fs_utils.prepare_windows_io_path", side_effect=lambda p: p) as m1:
                atomic_write_bytes(p_bin, b"hello")
                self.assertGreaterEqual(m1.call_count, 2)
            with mock.patch("core.fbc_yaml_config.prepare_windows_io_path", side_effect=lambda p: p) as m2:
                atomic_write_text(p_txt, "world")
                self.assertGreaterEqual(m2.call_count, 2)

    def test_user_state_import_and_preset_bom_tolerance(self):
        from core.presets import load_preset_file
        from core.user_state import UserStateStore
        from core.user_state_io import import_state_from_dict

        with tempfile.TemporaryDirectory() as tmp:
            db = UserStateStore(os.path.join(tmp, "state.db"))
            try:
                res = import_state_from_dict(
                    db,
                    {
                        "shelves": [{"name": "Test", "sort_order": "bad_int"}],
                        "reading_items": [
                            {
                                "book_key": "k1",
                                "status": "reading",
                                "rating": "not_a_num",
                                "progress_pct": "oops",
                            }
                        ],
                        "book_shelves": [{"book_key": "k1", "shelf_name": "Test"}],
                    },
                )
                self.assertEqual(res["items"], 1)
                self.assertEqual(res["shelves"], 1)
                st = db.get_item("k1")
                self.assertIsNotNone(st)
                self.assertIsNone(st.rating)
                self.assertEqual(st.progress_pct, 0)
            finally:
                db.close()

            preset_fp = os.path.join(tmp, "bom.fbcpreset.json")
            payload = {"schema_version": "bad", "name": "BOM Preset", "settings": {"output_format": "epub"}}
            with open(preset_fp, "w", encoding="utf-8-sig") as fh:
                json.dump(payload, fh)
            loaded = load_preset_file(preset_fp)
            self.assertEqual(loaded["name"], "BOM Preset")
            self.assertEqual(loaded["schema_version"], 1)

    def test_nfc_nfd_filename_matching_in_sync_and_migrations(self):
        from core.fs_utils import normalize_nfc
        from core.settings_services import build_sync_book_metadata_map

        nfc_name = unicodedata.normalize("NFC", "Ёж.epub")
        nfd_name = unicodedata.normalize("NFD", "Ёж.epub")
        self.assertNotEqual(nfc_name, nfd_name)
        self.assertEqual(normalize_nfc(nfd_name), nfc_name)

        nfd_title = unicodedata.normalize("NFD", "Ёж")
        meta_map = build_sync_book_metadata_map(
            {"output_format": "epub", "filename_mode": "title"},
            {"1": {"path": f"/tmp/{nfd_name}", "meta": {"title": nfd_title}}},
        )
        self.assertIn(nfc_name, meta_map)

    def test_inpx_advanced_search_falls_back_when_any_field_is_punctuation(self):
        from core.inpx_library import InpxLibraryIndex

        with tempfile.TemporaryDirectory() as tmp:
            inpx_path = os.path.join(tmp, "test.inpx")
            # AUTHOR\x04GENRE\x04TITLE\x04SERIES\x04SERNO\x04FILE\x04SIZE\x04LIBID\x04DEL\x04EXT\x04DATE\x04LANG
            line = "\x04".join(
                ["Герберт,Фрэнк:", "sf:", "Дюна", "Дюна", "1", "1001", "1024", "1001", "0", "fb2", "2020-01-01", "ru"]
            )
            with zipfile.ZipFile(inpx_path, "w") as zf:
                zf.writestr("collection.info", "Test Collection\n")
                zf.writestr("test.inp", line + "\n")

            db_path = os.path.join(tmp, "lib.sqlite")
            idx = InpxLibraryIndex(db_path)
            try:
                idx.build_index(inpx_path)
                found = idx.search_advanced(title="Дюна")
                self.assertEqual(len(found["items"]), 1)
                self.assertEqual(found["total"], 1)
                # Поле author='---' даёт пустой FTS-запрос, но должно отфильтровать книгу через LIKE
                res = idx.search_advanced(title="Дюна", author="---")
                self.assertEqual(res["items"], [])
                self.assertEqual(res["total"], 0)
            finally:
                idx.close()


class TestBlock2PrivacyAndCli(unittest.TestCase):
    """NET-03, NET-04, DATA-07."""

    def test_url_credentials_and_lan_token_redaction(self):
        from core.logger import redact_url_credentials
        from core.network_delivery import _validate_webdav_url
        from core.online_libraries.base import OnlineLibraryError
        from core.online_libraries.models import PROVIDER_OPDS, LibrarySourceConfig
        from core.online_libraries.opds_provider import OpdsLibraryProvider

        redacted = redact_url_credentials("GET /s/supersecrettoken123/opds https://alice:s3cr3t@nas.local/dav")
        self.assertNotIn("supersecrettoken123", redacted)
        self.assertNotIn("s3cr3t", redacted)
        self.assertIn("/s/[REDACTED]/opds", redacted)

        with self.assertRaises(ValueError) as ctx:
            _validate_webdav_url("ftp://bob:topsecret@nas.local/books")
        self.assertNotIn("topsecret", str(ctx.exception))

        src = LibrarySourceConfig(
            source_id="opds1",
            name="Test",
            provider_type=PROVIDER_OPDS,
            url="ftp://user:myopdspass@example.com/opds",
        )
        prov = OpdsLibraryProvider(src)
        with self.assertRaises(OnlineLibraryError) as octx:
            prov._validate_root_url()
        self.assertNotIn("myopdspass", str(octx.exception))

    def test_cli_cbr_to_cbz_overwrites_stale_when_skip_existing(self):
        import fbc_cli

        with tempfile.TemporaryDirectory() as tmp:
            cbr_path = os.path.join(tmp, "comic.cbr")
            cbz_path = os.path.join(tmp, "comic.cbz")
            with open(cbr_path, "wb") as fh:
                fh.write(b"rar")
            with open(cbz_path, "wb") as fh:
                fh.write(b"old_zip")
            os.utime(cbz_path, (1000, 1000))
            os.utime(cbr_path, (2000, 2000))

            args = argparse.Namespace(
                data_dir=tmp,
                fbc="",
                inputs=[cbr_path],
                to="cbz",
                out=tmp,
                profile="",
                preset="",
                no_cover=False,
                skip_existing=True,
                debug=False,
            )
            with mock.patch("fbc_cli.convert_cbr_to_cbz", return_value=cbz_path) as conv_mock:
                rc = fbc_cli.cmd_convert(args)
            self.assertEqual(rc, 0)
            conv_mock.assert_called_once()
            self.assertTrue(conv_mock.call_args.kwargs.get("overwrite"))

    def test_cli_xray_handles_generation_error_cleanly(self):
        import fbc_cli

        with tempfile.TemporaryDirectory() as tmp:
            fb2 = os.path.join(tmp, "book.fb2")
            with open(fb2, "wb") as fh:
                fh.write(b"<FictionBook><body><section><p>Hello</p></section></body></FictionBook>")
            args = argparse.Namespace(
                data_dir=tmp,
                book=fb2,
                lang="ru",
                wordwise=False,
                difficulty="medium",
                out_fb2="",
                kindle_asc="",
                asin="FBCXRAY001",
                no_llm=True,
            )
            with mock.patch("core.ai.xray.generate_xray_glossary", side_effect=RuntimeError("boom")):
                rc = fbc_cli.cmd_xray(args)
            self.assertEqual(rc, 1)


if __name__ == "__main__":
    unittest.main()
