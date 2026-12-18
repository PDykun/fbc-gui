"""Тесты переходного релиза (Bridge Release) FBC GUI v2.21 → Versto v3.0."""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
import urllib.request
from email.message import Message
from unittest import mock

from core import app_identity, autostart, config, notifier, updater, version
from core.i18n import LOCALE, init_locale
from core.migration_meta import (
    MIGRATION_META_FILENAME,
    MIGRATION_META_SCHEMA_VERSION,
    build_migration_meta,
    write_migration_meta,
)

_OLD_REPO = "PDykun/fbc-gui"
_NEW_REPO = "PDykun/versto"
_GH_BASE = "https://github.com"


def _gh_release_url(repo: str, path: str) -> str:
    return f"{_GH_BASE}/{repo}/releases/{path}"


def _sample_v3_manifest() -> dict:
    return {
        "version": "3.0.0",
        "release_date": "2027-02-01",
        "download_url": _gh_release_url(_NEW_REPO, "tag/v3.0.0"),
        "changelog": "FBC GUI is now Versto! All settings migrate automatically.",
        "schema_version": 2,
        "product": {
            "name": "Versto",
            "former_name": "FBC GUI",
            "slug": "versto",
            "renamed_in": "3.0.0",
        },
        "migration": {
            "rebrand": True,
            "show_notice_below": "3.0.0",
            "disable_inplace_update": True,
            "notice_ru": (
                "FBC GUI теперь называется Versto. Все ваши настройки, профили и CSS-стили "
                "автоматически перенесутся при первом запуске (исходные файлы останутся нетронутыми)."
            ),
            "notice_en": (
                "FBC GUI is now Versto. Your settings, profiles, and custom CSS presets "
                "will be migrated automatically on first launch (original files remain untouched)."
            ),
            "homebrew_hint": "brew upgrade --cask versto",
            "winget_hint": "winget upgrade PDykun.FBCGUI",
        },
        "assets": {
            "macos_arm64": _gh_release_url(_NEW_REPO, "download/v3.0.0/Versto-3.0.0-arm64.dmg"),
            "macos_x64": _gh_release_url(_NEW_REPO, "download/v3.0.0/Versto-3.0.0-x64.dmg"),
            "windows_x64": _gh_release_url(_NEW_REPO, "download/v3.0.0/Versto-3.0.0-setup.exe"),
        },
    }


def _mock_urlopen_json(payload: dict):
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    class _FakeResp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            self.close()
            return False

    def _opener(req, timeout=8, context=None):
        return _FakeResp(raw)

    return _opener


class TestLegacyVersionJson(unittest.TestCase):
    """1. Обратная совместимость со старым форматом version.json (v2.21 → v2.22)."""

    def test_legacy_manifest_v2_21_to_v2_22(self):
        legacy = {
            "version": "2.22",
            "build": 470,
            "release_date": "2027-01-10",
            "download_url": _gh_release_url(_OLD_REPO, "tag/v2.22"),
            "changelog": {"ru": "Исправления ошибок", "en": "Bug fixes"},
            "assets": {
                "macos-arm64": {
                    "url": _gh_release_url(_OLD_REPO, "download/v2.22/FBC_GUI-2.22-arm64.dmg"),
                    "filename": "FBC_GUI-2.22-arm64.dmg",
                    "sha256": "a" * 64,
                    "kind": "dmg",
                },
                "windows-x64": {
                    "url": _gh_release_url(_OLD_REPO, "download/v2.22/FBC_GUI-2.22-setup.exe"),
                    "filename": "FBC_GUI-2.22-setup.exe",
                    "sha256": "b" * 64,
                    "kind": "installer",
                },
            },
        }
        with mock.patch("core.updater.is_allowed_network_target", return_value=True), \
                mock.patch("urllib.request.urlopen", side_effect=_mock_urlopen_json(legacy)):
            res = updater.fetch_update_info(
                "2.21",
                460,
                lang="ru",
                sys_platform="darwin",
                machine="arm64",
            )

        self.assertIsNone(res["error"])
        self.assertTrue(res["has_update"])
        self.assertEqual(res["version"], "2.22")
        self.assertEqual(res["build"], 470)
        self.assertEqual(res["schema_version"], 1)
        self.assertFalse(res["is_rebrand"])
        self.assertFalse(res["disable_inplace_update"])
        self.assertEqual(res["filename"], "FBC_GUI-2.22-arm64.dmg")
        self.assertEqual(res["sha256"], "a" * 64)
        self.assertEqual(res["changelog"], "Исправления ошибок")


class TestRebrandSchemaV2(unittest.TestCase):
    """2. Парсинг Schema v2 + Rebrand Block (v2.21 → Versto 3.0.0)."""

    def test_v3_rebrand_manifest_macos_arm64_ru(self):
        manifest = _sample_v3_manifest()
        with mock.patch("core.updater.is_allowed_network_target", return_value=True), \
                mock.patch("urllib.request.urlopen", side_effect=_mock_urlopen_json(manifest)):
            res = updater.fetch_update_info(
                "2.21",
                460,
                lang="ru",
                sys_platform="darwin",
                machine="arm64",
            )

        self.assertIsNone(res["error"])
        self.assertTrue(res["has_update"])
        self.assertEqual(res["schema_version"], 2)
        self.assertTrue(res["is_rebrand"])
        self.assertTrue(res["disable_inplace_update"])
        self.assertEqual(res["product_name"], "Versto")
        self.assertEqual(res["former_name"], "FBC GUI")
        self.assertEqual(res["product_slug"], "versto")
        self.assertIn("Versto", res["rebrand_notice"])
        self.assertIn("настройки", res["rebrand_notice"])
        self.assertEqual(res["homebrew_hint"], "brew upgrade --cask versto")
        self.assertEqual(res["winget_hint"], "winget upgrade PDykun.FBCGUI")
        self.assertEqual(
            res["download_url"],
            _gh_release_url(_NEW_REPO, "download/v3.0.0/Versto-3.0.0-arm64.dmg"),
        )
        self.assertEqual(res["filename"], "Versto-3.0.0-arm64.dmg")
        self.assertEqual(res["release_page_url"], _gh_release_url(_NEW_REPO, "tag/v3.0.0"))

    def test_v3_rebrand_manifest_windows_x64_en(self):
        manifest = _sample_v3_manifest()
        with mock.patch("core.updater.is_allowed_network_target", return_value=True), \
                mock.patch("urllib.request.urlopen", side_effect=_mock_urlopen_json(manifest)):
            res = updater.fetch_update_info(
                "2.21",
                460,
                lang="en",
                sys_platform="win32",
                machine="AMD64",
            )

        self.assertIsNone(res["error"])
        self.assertTrue(res["has_update"])
        self.assertTrue(res["is_rebrand"])
        self.assertIn("migrated automatically", res["rebrand_notice"])
        self.assertEqual(res["filename"], "Versto-3.0.0-setup.exe")
        self.assertEqual(res["kind"], "installer")

    def test_asset_fallback_without_fbc_gui_prefix(self):
        manifest = {
            "version": "3.0.0",
            "assets": [
                {
                    "name": "Versto-3.0.0-x64.dmg",
                    "browser_download_url": _gh_release_url(_NEW_REPO, "download/v3.0.0/Versto-3.0.0-x64.dmg"),
                },
                {
                    "name": "Versto-3.0.0-arm64.dmg",
                    "browser_download_url": _gh_release_url(_NEW_REPO, "download/v3.0.0/Versto-3.0.0-arm64.dmg"),
                },
                {
                    "name": "Versto-3.0.0-setup.exe",
                    "browser_download_url": _gh_release_url(_NEW_REPO, "download/v3.0.0/Versto-3.0.0-setup.exe"),
                },
            ],
        }
        arm_asset = updater.select_update_asset(manifest, sys_platform="darwin", machine="arm64")
        x64_asset = updater.select_update_asset(manifest, sys_platform="darwin", machine="x86_64")
        win_asset = updater.select_update_asset(manifest, sys_platform="win32", machine="AMD64")

        self.assertEqual(arm_asset["filename"], "Versto-3.0.0-arm64.dmg")
        self.assertEqual(x64_asset["filename"], "Versto-3.0.0-x64.dmg")
        self.assertEqual(win_asset["filename"], "Versto-3.0.0-setup.exe")

    def test_is_rebrand_release_helper_edge_cases(self):
        m_by_product = {
            "version": "3.0.0",
            "product": {"name": "Versto", "renamed_in": "3.0.0"},
        }
        self.assertTrue(updater.is_rebrand_release(m_by_product, "2.21", current_app_name="FBC GUI"))
        self.assertFalse(updater.is_rebrand_release(m_by_product, "3.0.0", current_app_name="FBC GUI"))
        self.assertFalse(updater.is_rebrand_release(m_by_product, "3.1.0", current_app_name="FBC GUI"))

        m_v3 = _sample_v3_manifest()
        self.assertFalse(updater.is_rebrand_release(m_v3, "3.0.0"))


class TestMalformedVersionJsonFallback(unittest.TestCase):
    """3. Частичный / нестандартный version.json с неизвестными полями и битыми типами."""

    def test_unknown_fields_and_invalid_block_types(self):
        weird = {
            "version": "3.0.0",
            "schema_version": "not-an-int",
            "product": "unexpected-string",
            "migration": ["not", "a", "dict"],
            "future_block_v9": {"nested": [1, 2, 3]},
            "download_url": _gh_release_url(_NEW_REPO, "tag/v3.0.0"),
        }
        with mock.patch("core.updater.is_allowed_network_target", return_value=True), \
                mock.patch("urllib.request.urlopen", side_effect=_mock_urlopen_json(weird)):
            res = updater.fetch_update_info("2.21", 460, lang="ru")

        self.assertIsNone(res["error"])
        self.assertTrue(res["has_update"])
        self.assertEqual(res["schema_version"], 1)
        self.assertFalse(res["is_rebrand"])
        self.assertEqual(res["download_url"], _gh_release_url(_NEW_REPO, "tag/v3.0.0"))

    def test_partial_rebrand_with_empty_notices(self):
        partial = {
            "version": "3.0.0",
            "schema_version": 2,
            "product": {"name": "Versto"},
            "migration": {"rebrand": True},
        }
        info = updater.parse_rebrand_info(partial, "2.21", current_app_name="FBC GUI", lang="ru")
        self.assertTrue(info["is_rebrand"])
        self.assertEqual(info["product_name"], "Versto")
        self.assertEqual(info["former_name"], "FBC GUI")
        self.assertEqual(info["rebrand_notice"], "")


class TestHttpRedirectResilience(unittest.TestCase):
    """4. HTTP 301 / 308 редирект PDykun/fbc-gui → PDykun/versto с сохранением заголовков."""

    def _run_redirect_test(self, status_code: int):
        old_url = updater.DEFAULT_MANIFEST_URL
        new_url = old_url.replace(_OLD_REPO, _NEW_REPO)
        handler = updater._SafeRedirectHandler(
            require_https=True,
            max_redirects=5,
            allowed_hosts=updater.DEFAULT_ALLOWED_UPDATE_HOSTS,
        )
        req = urllib.request.Request(
            old_url,
            headers={
                "User-Agent": "FBC-GUI/2.21",
                "Accept": "application/json",
            },
        )
        hdrs = Message()
        hdrs["Location"] = new_url

        with mock.patch("core.updater.is_allowed_network_target", return_value=True):
            new_req = handler.redirect_request(req, io.BytesIO(b""), status_code, "Moved", hdrs, new_url)

        self.assertIsNotNone(new_req)
        self.assertEqual(new_req.full_url, new_url)
        self.assertNotIn("fbc-gui", new_req.full_url)
        self.assertEqual(new_req.get_header("User-agent"), "FBC-GUI/2.21")
        self.assertEqual(new_req.get_header("Accept"), "application/json")
        self.assertTrue(hasattr(handler, "http_error_308"))

    def test_301_redirect_fbc_gui_to_versto(self):
        self._run_redirect_test(301)

    def test_308_redirect_fbc_gui_to_versto(self):
        self._run_redirect_test(308)

    def test_fetch_update_info_succeeds_after_redirect_without_fbc_gui_in_final_url(self):
        manifest = _sample_v3_manifest()
        seen_headers = {}

        def _fake_safe_urlopen(req, **kwargs):
            seen_headers.update({k.lower(): v for k, v in req.header_items()})

            class _Resp(io.BytesIO):
                url = _gh_release_url(_NEW_REPO, "download/v3.0.0/version.json")

                def __enter__(self):
                    return self

                def __exit__(self, exc_type, exc, tb):
                    self.close()
                    return False

            return _Resp(json.dumps(manifest).encode("utf-8"))

        with mock.patch("core.updater.safe_urlopen", side_effect=_fake_safe_urlopen):
            res = updater.fetch_update_info("2.21", 460, lang="en", sys_platform="darwin", machine="arm64")

        self.assertIsNone(res["error"])
        self.assertTrue(res["has_update"])
        self.assertTrue(res["is_rebrand"])
        self.assertEqual(seen_headers.get("user-agent"), f"{app_identity.USER_AGENT_PRODUCT}/2.21")
        self.assertEqual(seen_headers.get("accept"), "application/json")


class TestMigrationMeta(unittest.TestCase):
    """5. Генерация, атомарное обновление и отказоустойчивость migration_meta.json."""

    def test_write_and_update_migration_meta(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            settings_path = os.path.join(tmpdir, "settings.json")
            fbc_config_path = os.path.join(tmpdir, "config.yaml")
            css_path = os.path.join(tmpdir, "custom.css")
            fonts_dir = os.path.join(tmpdir, "fonts")
            presets_dir = os.path.join(tmpdir, "presets")
            fbc_cmd = os.path.join(tmpdir, "bin", "fbc")

            out_path = write_migration_meta(
                base_dir=tmpdir,
                app_version="2.21",
                app_settings={"user_state_db_path": ""},
                fbc_config_path=fbc_config_path,
                css_path=css_path,
                fonts_dir=fonts_dir,
                settings_path=settings_path,
                presets_dir=presets_dir,
                fbc_cmd=fbc_cmd,
            )
            self.assertEqual(out_path, os.path.join(tmpdir, MIGRATION_META_FILENAME))
            self.assertTrue(os.path.isfile(out_path))

            with open(out_path, encoding="utf-8") as fh:
                data = json.load(fh)

            self.assertEqual(data["schema_version"], MIGRATION_META_SCHEMA_VERSION)
            self.assertEqual(data["app_name"], app_identity.APP_NAME)
            self.assertEqual(data["app_version"], "2.21")
            self.assertEqual(data["platform"], sys.platform)
            self.assertTrue(data["updated_at"].endswith("Z"))
            self.assertEqual(data["keyring"]["service"], app_identity.KEYRING_SERVICE)
            self.assertEqual(data["qsettings"]["organization"], app_identity.ORG_NAME)
            self.assertEqual(data["qsettings"]["application"], app_identity.APP_NAME)
            self.assertEqual(data["paths"]["base_dir"], os.path.abspath(tmpdir))
            self.assertEqual(data["paths"]["settings"], os.path.abspath(settings_path))
            self.assertEqual(data["paths"]["config"], os.path.abspath(fbc_config_path))
            self.assertEqual(data["paths"]["css"], os.path.abspath(css_path))
            self.assertEqual(data["paths"]["fonts_dir"], os.path.abspath(fonts_dir))
            self.assertEqual(data["paths"]["presets_dir"], os.path.abspath(presets_dir))
            self.assertEqual(data["paths"]["fbc_cmd"], os.path.abspath(fbc_cmd))

            out_path2 = write_migration_meta(base_dir=tmpdir, app_version="2.21")
            self.assertEqual(out_path2, out_path)
            leftovers = [f for f in os.listdir(tmpdir) if f.endswith(".tmp")]
            self.assertEqual(leftovers, [])

    def test_write_migration_meta_error_does_not_raise(self):
        with mock.patch("core.migration_meta.atomic_write_text", side_effect=PermissionError("read-only")):
            res = write_migration_meta(base_dir="/tmp/nonexistent_readonly_meta_test", app_version="2.21")
        self.assertIsNone(res)

    def test_build_migration_meta_respects_custom_user_state_db(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            custom_db = os.path.join(tmpdir, "cloud_sync", "user_state.db")
            meta = build_migration_meta(
                base_dir=tmpdir,
                app_version="2.21",
                app_settings={"user_state_db_path": custom_db},
            )
            self.assertEqual(meta["paths"]["user_state_db"], os.path.abspath(custom_db))


class TestV3IdentityConstants(unittest.TestCase):
    """6. Константы бренда, путей настроек и системных идентификаторов Versto v3.0."""

    def test_identity_constants_switched_to_versto(self):
        self.assertEqual(app_identity.APP_NAME, "Versto")
        self.assertEqual(app_identity.APP_FORMER_NAME, "FBC GUI")
        self.assertEqual(app_identity.APP_SLUG, "versto")
        self.assertEqual(app_identity.USER_DATA_DIR_NAME, "Versto")
        self.assertEqual(app_identity.APP_URL, "versto.pashka.eu")
        self.assertEqual(app_identity.GITHUB_REPO, _NEW_REPO)
        self.assertEqual(updater.DEFAULT_GITHUB_REPO, _NEW_REPO)
        self.assertEqual(
            updater.DEFAULT_MANIFEST_URL,
            _gh_release_url(_NEW_REPO, "latest/download/version.json"),
        )
        self.assertEqual(version.__app_name__, "Versto")
        self.assertEqual(config.KEYRING_SERVICE, "Versto")
        self.assertEqual(config.LEGACY_KEYRING_SERVICE, "FBC_GUI")
        self.assertEqual(autostart.MACOS_AGENT_LABEL, "eu.pashka.versto")
        self.assertEqual(autostart.WINDOWS_RUN_VALUE_NAME, "Versto")
        self.assertEqual(notifier.WINDOWS_APP_USER_MODEL_ID, "eu.pashka.versto")

    def test_cli_data_dir_uses_versto(self):
        import fbc_cli

        with mock.patch.dict(os.environ, {}, clear=False), \
                mock.patch("fbc_cli.os.path.isfile", return_value=False):
            os.environ.pop("FBC_GUI_DATA_DIR", None)
            data_dir = fbc_cli.resolve_cli_data_dir()
        self.assertTrue(data_dir.endswith(os.path.join("Versto")))


class TestRebrandUiHandoff(unittest.TestCase):
    """Проверка RebrandUpdateDialog и отключения in-place обновления в UpdatesController."""

    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication

        cls._app = QApplication.instance() or QApplication([])
        locales_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "locales")
        init_locale(locales_dir, locales_dir)

    def test_rebrand_dialog_ru_and_en_and_fallback(self):
        from ui.dialogs.setup_update import RebrandUpdateDialog

        prev_lang = LOCALE.lang_code
        try:
            LOCALE.set_language("ru")
            dlg_ru = RebrandUpdateDialog(
                None,
                new_name="Versto",
                former_name="FBC GUI",
                new_ver="3.0.0",
                cur_ver="2.21",
                cur_build=461,
                notice="",
                pkg_hint="brew upgrade --cask versto",
            )
            try:
                self.assertIn("Versto 3.0.0", dlg_ru.lbl_heading.text())
                self.assertIn("ранее FBC GUI", dlg_ru.lbl_heading.text())
                self.assertIn("Versto", dlg_ru.lbl_notice.text())
                self.assertIsNotNone(dlg_ru.hint_edit)
                self.assertEqual(dlg_ru.hint_edit.text(), "brew upgrade --cask versto")
                dlg_ru._copy_pkg_hint()
                self.assertEqual(dlg_ru.btn_copy_hint.text(), "Скопировано")
            finally:
                dlg_ru.deleteLater()

            LOCALE.set_language("en")
            dlg_en = RebrandUpdateDialog(
                None,
                new_name="Versto",
                former_name="FBC GUI",
                new_ver="3.0.0",
                cur_ver="2.21",
                cur_build=461,
                notice="Custom EN notice",
                pkg_hint="",
            )
            try:
                self.assertIn("Versto 3.0.0", dlg_en.lbl_heading.text())
                self.assertIn("formerly FBC GUI", dlg_en.lbl_heading.text())
                self.assertEqual(dlg_en.lbl_notice.text(), "Custom EN notice")
                self.assertIsNone(dlg_en.hint_edit)
            finally:
                dlg_en.deleteLater()
        finally:
            LOCALE.set_language(prev_lang)

    def test_updates_controller_never_starts_inplace_download_on_rebrand(self):
        from ui.controllers.updates_controller import UpdatesController

        class _DummyHost(UpdatesController):
            app_name = "FBC GUI"
            app_version = "2.21"
            build_number = 461
            _closing = False

            def __init__(self):
                self.app_settings = {}
                self.inplace_called = False

            def save_app_settings(self):
                pass

            def _start_update_download(self, _info):
                self.inplace_called = True

        host = _DummyHost()
        dl_url = _gh_release_url(_NEW_REPO, "download/v3.0.0/Versto-3.0.0-arm64.dmg")
        rebrand_result = {
            "has_update": True,
            "version": "3.0.0",
            "build": 500,
            "download_url": dl_url,
            "release_page_url": _gh_release_url(_NEW_REPO, "tag/v3.0.0"),
            "sha256": "c" * 64,
            "is_rebrand": True,
            "disable_inplace_update": True,
            "product_name": "Versto",
            "former_name": "FBC GUI",
            "rebrand_notice": "FBC GUI is now Versto.",
            "homebrew_hint": "brew upgrade --cask versto",
            "winget_hint": "winget upgrade PDykun.FBCGUI",
            "changelog": "Major rebrand release.",
            "error": None,
        }
        with mock.patch("ui.controllers.updates_controller.show_rebrand_update_dialog", return_value=True) as m_dlg, \
                mock.patch("ui.controllers.updates_controller.webbrowser.open") as m_open:
            host._on_update_check_finished(rebrand_result, manual=True)

        m_dlg.assert_called_once()
        self.assertFalse(host.inplace_called)
        m_open.assert_called_once_with(dl_url)


if __name__ == "__main__":
    unittest.main()
