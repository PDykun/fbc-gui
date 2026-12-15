"""Тесты core/fs_utils.py, core/config.py и core/migrations.py (Wave 2: F-26, F-28)."""

import errno
import glob
import os
import stat
import tempfile
import unittest
from unittest.mock import patch

from core.config import get_default_app_settings, load_app_settings, save_app_settings
from core.fbc_yaml_config import migrate_fbc_config_211, update_fbc_config_file
from core.fs_utils import _strip_win_extended_prefix, atomic_replace, ensure_within_dir, to_win_extended_path
from core.migrations import (
    _MIGRATION_REGISTRY,
    load_migration_state,
    run_startup_migrations,
    save_migration_state,
)


class TestWinExtendedPathNormalization(unittest.TestCase):
    def test_normalizes_dotdot_and_repeated_slashes_drive_path(self):
        out = to_win_extended_path(r"C:\Books\..\Library///Author\.\book.epub", platform_name="win32")
        self.assertEqual(out, r"\\?\C:\Library\Author\book.epub")

    def test_normalizes_dotdot_and_repeated_slashes_unc_path(self):
        out = to_win_extended_path(r"\\server\share\dir\..\sub///book.epub", platform_name="win32")
        self.assertEqual(out, r"\\?\UNC\server\share\sub\book.epub")

    def test_non_windows_unchanged(self):
        p = "/tmp/a/../b///c.epub"
        self.assertEqual(to_win_extended_path(p, platform_name="darwin"), p)

    def test_already_extended_unchanged(self):
        p = r"\\?\C:\Books\book.epub"
        self.assertEqual(to_win_extended_path(p, platform_name="win32"), p)

    def test_ensure_within_dir_normalizes_win_extended_prefix(self):
        from pathlib import Path, PureWindowsPath

        self.assertEqual(str(_strip_win_extended_prefix(Path(r"\\?\C:\Books\a.fb2"))), r"C:\Books\a.fb2")
        self.assertEqual(str(_strip_win_extended_prefix(Path(r"\\?\UNC\srv\share\a.fb2"))), r"\\srv\share\a.fb2")

        class _FakeWinPath(PureWindowsPath):
            def resolve(self):
                return self

        with patch("core.fs_utils.Path", _FakeWinPath):
            resolved = ensure_within_dir(
                r"C:\Temp\lib_files",
                r"\\?\C:\Temp\lib_files\Author\book.fb2",
            )
            self.assertEqual(str(resolved), r"C:\Temp\lib_files\Author\book.fb2")
            with self.assertRaises(ValueError):
                ensure_within_dir(
                    r"C:\Temp\lib_files",
                    r"\\?\C:\Other\book.fb2",
                )

        with tempfile.TemporaryDirectory() as tmp:
            inner = os.path.join(tmp, "sub", "book.fb2")
            res = ensure_within_dir(tmp, inner)
            self.assertEqual(res, Path(inner).resolve())
            with self.assertRaises(ValueError):
                ensure_within_dir(tmp, os.path.join(tmp, "..", "escape.fb2"))

    def test_cross_device_atomic_replace_on_exdev(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "src.bin")
            dst = os.path.join(tmp, "dst.bin")
            with open(src, "wb") as fh:
                fh.write(b"payload-123")
            real_replace = os.replace
            calls = {"n": 0}

            def _flaky_replace(s, d):
                calls["n"] += 1
                if calls["n"] == 1:
                    raise OSError(errno.EXDEV, "Invalid cross-device link")
                return real_replace(s, d)

            with patch("core.fs_utils.os.replace", side_effect=_flaky_replace):
                atomic_replace(src, dst, allow_cross_device=True)

            self.assertTrue(os.path.isfile(dst))
            with open(dst, "rb") as fh:
                self.assertEqual(fh.read(), b"payload-123")


class TestConfigAndMigrationResilience(unittest.TestCase):
    def test_save_functions_return_bool(self):
        with tempfile.TemporaryDirectory() as tmp:
            st_path = os.path.join(tmp, "settings.json")
            self.assertTrue(save_app_settings(st_path, get_default_app_settings()))
            with patch("core.config.atomic_write_text", side_effect=OSError("disk full")):
                self.assertFalse(save_app_settings(st_path, get_default_app_settings()))

            self.assertFalse(update_fbc_config_file(os.path.join(tmp, "missing.yaml"), "", {}))
            self.assertFalse(migrate_fbc_config_211(os.path.join(tmp, "missing.yaml"), ""))

            self.assertTrue(save_migration_state(tmp, {"schema_version": 1, "last_migrated_build": 100}))
            self.assertFalse(save_migration_state("", {"schema_version": 1}))

    def test_corrupt_settings_backup_is_timestamped_0600_and_redacted(self):
        with tempfile.TemporaryDirectory() as tmp:
            st_path = os.path.join(tmp, "settings.json")
            with open(st_path, "w", encoding="utf-8") as fh:
                fh.write('{"smtp_password": "super-secret-value", "ai_llm_api_key": "sk-12345", BROKEN')

            app_settings = get_default_app_settings()
            load_app_settings(st_path, app_settings)

            backups = glob.glob(os.path.join(tmp, "settings.json.corrupt.*.bak"))
            self.assertEqual(len(backups), 1)
            bak = backups[0]
            with open(bak, encoding="utf-8") as fh:
                content = fh.read()
            self.assertNotIn("super-secret-value", content)
            self.assertNotIn("sk-12345", content)
            self.assertIn("[REDACTED]", content)
            if os.name != "nt":
                mode = stat.S_IMODE(os.stat(bak).st_mode)
                self.assertEqual(mode, 0o600)

    def test_failed_migration_does_not_bump_last_migrated_build(self):
        with tempfile.TemporaryDirectory() as tmp:
            presets_dir = os.path.join(tmp, "presets")
            bundled_dir = os.path.join(tmp, "bundled")
            os.makedirs(presets_dir, exist_ok=True)
            os.makedirs(bundled_dir, exist_ok=True)
            save_migration_state(
                tmp,
                {
                    "schema_version": 1,
                    "last_migrated_build": 390,
                    "applied_migrations": [],
                    "builtin_preset_baselines": {},
                },
            )

            def _boom(_ctx):
                raise RuntimeError("simulated migration failure")

            with patch.object(
                __import__("core.migrations", fromlist=["_MIGRATION_REGISTRY"]),
                "_MIGRATION_REGISTRY",
                [("999_failing_test_mig", _boom)],
            ):
                report = run_startup_migrations(
                    tmp,
                    bundled_dir,
                    presets_dir,
                    current_build=398,
                )

            self.assertEqual(report.failed_migrations, ["999_failing_test_mig"])
            state = load_migration_state(tmp)
            self.assertEqual(state["last_migrated_build"], 390)
            self.assertNotIn("999_failing_test_mig", state["applied_migrations"])
            self.assertTrue(len(_MIGRATION_REGISTRY) >= 1)


if __name__ == "__main__":
    unittest.main()
