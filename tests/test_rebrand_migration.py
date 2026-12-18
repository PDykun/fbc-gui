"""Тесты автомиграции FBC GUI v2.x → Versto v3.0 (данные, пути, keyring, автозапуск)."""

from __future__ import annotations

import json
import os
import plistlib
import tempfile
import unittest
from unittest import mock

from core import config, logger
from core.app_identity import (
    KEYRING_SERVICE,
    LEGACY_KEYRING_SERVICE,
    LEGACY_MACOS_AGENT_LABEL,
    LEGACY_WINDOWS_RUN_VALUE_NAME,
    MACOS_AGENT_LABEL,
    WINDOWS_RUN_VALUE_NAME,
)
from core.legacy_rebrand_migration import (
    REBRAND_MIGRATION_MARKER,
    migrate_from_legacy_fbc_gui,
    resolve_legacy_user_data_dir,
)
from core.migration_meta import write_migration_meta


class _FakeWinReg:
    HKEY_CURRENT_USER = object()
    KEY_READ = 1
    KEY_SET_VALUE = 2
    REG_SZ = 1

    def __init__(self, initial: dict[str, str] | None = None):
        self.values: dict[str, str] = dict(initial or {})

    class _KeyCtx:
        def __init__(self, store):
            self.store = store

        def __enter__(self):
            return self.store

        def __exit__(self, exc_type, exc, tb):
            return False

    def OpenKey(self, _hive, _path, _reserved=0, _access=0):
        return self._KeyCtx(self.values)

    def QueryValueEx(self, key_store, name):
        if name not in key_store:
            raise FileNotFoundError(name)
        return key_store[name], self.REG_SZ

    def SetValueEx(self, key_store, name, _reserved, _reg_type, value):
        key_store[name] = value

    def DeleteValue(self, key_store, name):
        if name not in key_store:
            raise FileNotFoundError(name)
        del key_store[name]


class TestLegacyRebrandMigration(unittest.TestCase):
    def test_resolve_legacy_user_data_dir_platforms(self):
        mac = resolve_legacy_user_data_dir(sys_platform="darwin", home_dir="/Users/alice")
        self.assertEqual(mac, os.path.abspath("/Users/alice/Library/Application Support/FBC_GUI"))

        win = resolve_legacy_user_data_dir(sys_platform="win32", home_dir="/Users/alice", appdata="/Users/alice/AppData/Roaming")
        self.assertEqual(win, os.path.abspath("/Users/alice/AppData/Roaming/FBC_GUI"))

        lin = resolve_legacy_user_data_dir(sys_platform="linux", home_dir="/home/alice")
        self.assertEqual(lin, os.path.abspath("/home/alice/.config/FBC_GUI"))

    def test_migration_with_meta_copies_data_rewrites_internal_paths_and_preserves_legacy(self):
        with tempfile.TemporaryDirectory() as tmp:
            legacy_dir = os.path.join(tmp, "FBC_GUI")
            target_dir = os.path.join(tmp, "Versto")
            external_books = os.path.join(tmp, "MyBooks")
            os.makedirs(os.path.join(legacy_dir, "presets"), exist_ok=True)
            os.makedirs(os.path.join(legacy_dir, "fonts"), exist_ok=True)
            os.makedirs(external_books, exist_ok=True)

            legacy_settings = {
                "language": "ru",
                "output_dir": external_books,
                "user_state_db_path": os.path.join(legacy_dir, "user_state.db"),
                "online_libraries_dir": os.path.join(legacy_dir, "online_libraries"),
            }
            with open(os.path.join(legacy_dir, "settings.json"), "w", encoding="utf-8") as fh:
                json.dump(legacy_settings, fh)
            with open(os.path.join(legacy_dir, "config.yaml"), "w", encoding="utf-8") as fh:
                fh.write(f'stylesheet_path: "{os.path.join(legacy_dir, "ebook_styles.css")}"\n')
            with open(os.path.join(legacy_dir, "ebook_styles.css"), "w", encoding="utf-8") as fh:
                fh.write("body { font-size: 1em; }\n")
            with open(os.path.join(legacy_dir, "presets", "my.fbcpreset.json"), "w", encoding="utf-8") as fh:
                fh.write('{"name": "My Preset", "settings": {}}\n')
            with open(os.path.join(legacy_dir, "user_state.db"), "wb") as fh:
                fh.write(b"SQLite-stub")

            write_migration_meta(
                base_dir=legacy_dir,
                app_name="FBC GUI",
                app_version="2.21",
                app_build=462,
                app_settings=legacy_settings,
            )

            report = migrate_from_legacy_fbc_gui(
                target_dir,
                legacy_dir=legacy_dir,
                migrate_keyring=False,
                migrate_autostart=False,
            )

            self.assertTrue(report["migrated"])
            self.assertEqual(report["source_version"], "2.21")
            self.assertIn("settings.json", report["copied_items"])
            self.assertIn("presets", report["copied_items"])
            self.assertGreaterEqual(report["rewritten_paths_count"], 3)
            self.assertTrue(os.path.isfile(os.path.join(target_dir, REBRAND_MIGRATION_MARKER)))
            self.assertTrue(os.path.isfile(os.path.join(target_dir, "presets", "my.fbcpreset.json")))

            # Внутренние пути переписаны, внешние не тронуты
            with open(os.path.join(target_dir, "settings.json"), encoding="utf-8") as fh:
                new_st = json.load(fh)
            self.assertEqual(new_st["output_dir"], external_books)
            self.assertEqual(new_st["user_state_db_path"], os.path.join(target_dir, "user_state.db"))
            self.assertEqual(new_st["online_libraries_dir"], os.path.join(target_dir, "online_libraries"))

            with open(os.path.join(target_dir, "config.yaml"), encoding="utf-8") as fh:
                new_cfg = fh.read()
            self.assertIn(os.path.join(target_dir, "ebook_styles.css"), new_cfg)
            self.assertNotIn(legacy_dir, new_cfg)

            # Исходная папка FBC_GUI осталась полностью нетронутой
            with open(os.path.join(legacy_dir, "settings.json"), encoding="utf-8") as fh:
                orig_st = json.load(fh)
            self.assertEqual(orig_st["user_state_db_path"], os.path.join(legacy_dir, "user_state.db"))

            # Повторный вызов идемпотентен (no-op)
            second = migrate_from_legacy_fbc_gui(
                target_dir,
                legacy_dir=legacy_dir,
                migrate_keyring=False,
                migrate_autostart=False,
            )
            self.assertFalse(second["migrated"])
            self.assertEqual(second["reason"], "already_initialized")

    def test_migration_fallback_without_migration_meta_pre_v2_21(self):
        with tempfile.TemporaryDirectory() as tmp:
            legacy_dir = os.path.join(tmp, "FBC_GUI")
            target_dir = os.path.join(tmp, "Versto")
            os.makedirs(legacy_dir, exist_ok=True)
            with open(os.path.join(legacy_dir, "settings.json"), "w", encoding="utf-8") as fh:
                json.dump({"language": "en", "theme": "Modern"}, fh)

            report = migrate_from_legacy_fbc_gui(
                target_dir,
                legacy_dir=legacy_dir,
                migrate_keyring=False,
                migrate_autostart=False,
            )
            self.assertTrue(report["migrated"])
            self.assertEqual(report["source_version"], "")
            self.assertTrue(os.path.isfile(os.path.join(target_dir, "settings.json")))

    def test_keyring_migration_and_legacy_fallback_read(self):
        store: dict[tuple[str, str], str] = {
            (LEGACY_KEYRING_SERVICE, config.KEYRING_SMTP_ACCOUNT): "smtp-secret-123",
            (LEGACY_KEYRING_SERVICE, config.KEYRING_AI_LLM_ACCOUNT): "llm-key-xyz",
            (LEGACY_KEYRING_SERVICE, "online_lib_at_token"): "at-token-777",
        }

        def fake_get(service, account):
            return store.get((service, account))

        def fake_set(service, account, secret):
            store[(service, account)] = secret

        with tempfile.TemporaryDirectory() as tmp:
            legacy_dir = os.path.join(tmp, "FBC_GUI")
            target_dir = os.path.join(tmp, "Versto")
            os.makedirs(legacy_dir, exist_ok=True)
            with open(os.path.join(legacy_dir, "settings.json"), "w", encoding="utf-8") as fh:
                json.dump({"language": "ru"}, fh)

            fake_kr = mock.MagicMock()
            fake_kr.get_password.side_effect = fake_get
            fake_kr.set_password.side_effect = fake_set

            with mock.patch.object(config, "HAS_KEYRING", True), \
                    mock.patch.object(config, "keyring", fake_kr):
                report = migrate_from_legacy_fbc_gui(
                    target_dir,
                    legacy_dir=legacy_dir,
                    migrate_keyring=True,
                    migrate_autostart=False,
                )
                self.assertTrue(report["migrated"])
                self.assertEqual(report["migrated_secrets_count"], 2)
                # Новые записи созданы в Versto, старые в FBC_GUI не удалены
                self.assertEqual(store[(KEYRING_SERVICE, config.KEYRING_SMTP_ACCOUNT)], "smtp-secret-123")
                self.assertEqual(store[(KEYRING_SERVICE, config.KEYRING_AI_LLM_ACCOUNT)], "llm-key-xyz")
                self.assertEqual(store[(LEGACY_KEYRING_SERVICE, config.KEYRING_SMTP_ACCOUNT)], "smtp-secret-123")

                # Динамический аккаунт онлайн-библиотеки читается через fallback из FBC_GUI
                self.assertEqual(config._load_secret_secure("online_lib_at_token"), "at-token-777")

    def test_macos_autostart_migration_replaces_old_launch_agent(self):
        with tempfile.TemporaryDirectory() as tmp:
            home_dir = os.path.join(tmp, "home")
            agents_dir = os.path.join(home_dir, "Library", "LaunchAgents")
            os.makedirs(agents_dir, exist_ok=True)
            old_plist = os.path.join(agents_dir, f"{LEGACY_MACOS_AGENT_LABEL}.plist")
            new_plist = os.path.join(agents_dir, f"{MACOS_AGENT_LABEL}.plist")

            with open(old_plist, "wb") as fh:
                plistlib.dump(
                    {
                        "Label": LEGACY_MACOS_AGENT_LABEL,
                        "ProgramArguments": ["/Applications/FBC GUI.app/Contents/MacOS/FBC GUI", "--minimized"],
                        "RunAtLoad": True,
                    },
                    fh,
                )

            legacy_dir = os.path.join(tmp, "FBC_GUI")
            target_dir = os.path.join(tmp, "Versto")
            os.makedirs(legacy_dir, exist_ok=True)
            with open(os.path.join(legacy_dir, "settings.json"), "w", encoding="utf-8") as fh:
                json.dump({"autostart_enabled": "true"}, fh)

            report = migrate_from_legacy_fbc_gui(
                target_dir,
                legacy_dir=legacy_dir,
                sys_platform="darwin",
                home_dir=home_dir,
                migrate_keyring=False,
                migrate_autostart=True,
                current_autostart_args=["/Applications/Versto.app/Contents/MacOS/Versto", "--minimized"],
            )
            self.assertTrue(report["migrated"])
            self.assertTrue(report["autostart_migrated"])
            self.assertFalse(os.path.exists(old_plist))
            self.assertTrue(os.path.isfile(new_plist))
            with open(new_plist, "rb") as fh:
                new_payload = plistlib.load(fh)
            self.assertEqual(new_payload["Label"], MACOS_AGENT_LABEL)
            self.assertEqual(
                new_payload["ProgramArguments"],
                ["/Applications/Versto.app/Contents/MacOS/Versto", "--minimized"],
            )

    def test_windows_autostart_migration_replaces_old_run_value(self):
        fake_wr = _FakeWinReg({LEGACY_WINDOWS_RUN_VALUE_NAME: r'"C:\Program Files\FBC GUI\FBC_GUI.exe" --minimized'})
        with tempfile.TemporaryDirectory() as tmp:
            legacy_dir = os.path.join(tmp, "FBC_GUI")
            target_dir = os.path.join(tmp, "Versto")
            os.makedirs(legacy_dir, exist_ok=True)
            with open(os.path.join(legacy_dir, "settings.json"), "w", encoding="utf-8") as fh:
                json.dump({"autostart_enabled": "true"}, fh)

            report = migrate_from_legacy_fbc_gui(
                target_dir,
                legacy_dir=legacy_dir,
                sys_platform="win32",
                migrate_keyring=False,
                migrate_autostart=True,
                winreg_module=fake_wr,
                current_autostart_args=[r"C:\Program Files\Versto\Versto.exe", "--minimized"],
            )
            self.assertTrue(report["migrated"])
            self.assertTrue(report["autostart_migrated"])
            self.assertNotIn(LEGACY_WINDOWS_RUN_VALUE_NAME, fake_wr.values)
            self.assertIn(WINDOWS_RUN_VALUE_NAME, fake_wr.values)
            self.assertIn("Versto.exe", fake_wr.values[WINDOWS_RUN_VALUE_NAME])

    def test_file_log_disable_env_supports_both_legacy_and_versto(self):
        with mock.patch.dict(os.environ, {"FBC_GUI_DISABLE_FILE_LOG": "1", "VERSTO_DISABLE_FILE_LOG": ""}, clear=False):
            self.assertTrue(logger._is_file_log_disabled())
        with mock.patch.dict(os.environ, {"FBC_GUI_DISABLE_FILE_LOG": "", "VERSTO_DISABLE_FILE_LOG": "1"}, clear=False):
            self.assertTrue(logger._is_file_log_disabled())
        with mock.patch.dict(os.environ, {"FBC_GUI_DISABLE_FILE_LOG": "", "VERSTO_DISABLE_FILE_LOG": ""}, clear=False):
            self.assertFalse(logger._is_file_log_disabled())


if __name__ == "__main__":
    unittest.main()
