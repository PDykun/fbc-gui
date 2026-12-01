"""Проверки локальных gitignored релизных скриптов (update_version_json.py, installer.iss).

Намеренно вынесены из ``test_*.py``, чтобы ``unittest discover -s tests`` на GitHub CI
не давал скрытых пропусков (SKIPPED). При запуске через pytest помечены маркером
``@pytest.mark.local_release`` (исключаются флагом ``pytest -m "not local_release"``).
"""

import contextlib
import importlib
import io
import json
import os
import tempfile
import unittest

try:
    import pytest

    local_release = pytest.mark.local_release
except ImportError:

    def local_release(obj):
        return obj


@local_release
class TestLocalReleaseScripts(unittest.TestCase):
    def test_update_manifest_resets_stale_assets_on_version_change(self):
        update_manifest = importlib.import_module("update_version_json").update_manifest

        with tempfile.TemporaryDirectory() as td:
            manifest_path = os.path.join(td, "version.json")
            with open(manifest_path, "w", encoding="utf-8") as fh:
                json.dump(
                    {
                        "version": "2.9",
                        "build": 69,
                        "assets": {"macos-arm64": {"filename": "old.dmg", "sha256": "a" * 64}},
                        "downloads": {
                            "macos-arm64": "https://example.invalid/old.dmg",
                            "darwin": "https://example.invalid/old.dmg",
                        },
                    },
                    fh,
                )

            with contextlib.redirect_stdout(io.StringIO()):
                update_manifest(manifest_path, td, "2.9.1", 75)
            with open(manifest_path, encoding="utf-8") as fh:
                updated = json.load(fh)

            self.assertEqual(updated["version"], "2.9.1")
            self.assertEqual(updated["build"], 75)
            self.assertEqual(updated["assets"], {})
            self.assertEqual(updated["downloads"], {})

    def test_update_manifest_resets_stale_assets_on_build_only_change(self):
        update_manifest = importlib.import_module("update_version_json").update_manifest

        with tempfile.TemporaryDirectory() as td:
            manifest_path = os.path.join(td, "version.json")
            with open(manifest_path, "w", encoding="utf-8") as fh:
                json.dump(
                    {
                        "version": "2.11",
                        "build": 114,
                        "assets": {"macos-arm64": {"filename": "old.dmg", "sha256": "a" * 64}},
                        "downloads": {"macos-arm64": "https://example.invalid/old.dmg"},
                    },
                    fh,
                )

            with contextlib.redirect_stdout(io.StringIO()):
                update_manifest(manifest_path, td, "2.11", 115)
            with open(manifest_path, encoding="utf-8") as fh:
                updated = json.load(fh)

            self.assertEqual(updated["version"], "2.11")
            self.assertEqual(updated["build"], 115)
            self.assertEqual(updated["assets"], {})
            self.assertEqual(updated["downloads"], {})

    def test_local_installer_iss_matches_silent_autorestart_contract(self):
        repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        iss_path = os.path.join(repo_root, "installer.iss")
        self.assertTrue(os.path.isfile(iss_path), "installer.iss must exist for local_release checks")
        with open(iss_path, encoding="utf-8") as fh:
            iss_src = fh.read()
        self.assertIn("Check: ShouldAutoLaunchSilent", iss_src)
        self.assertIn("AUTORESTART", iss_src)
        self.assertIn("MyAppBuild", iss_src)
        self.assertIn("MyAppFullVersion", iss_src)

    def test_update_version_json_extract_app_meta_matches_version_module(self):
        import core.version as version_mod
        import fbc_gui

        update_version_json = importlib.import_module("update_version_json")
        ver, bld = update_version_json.extract_app_meta(fbc_gui.__file__)
        self.assertEqual((ver, bld), (version_mod.__version__, version_mod.__build__))


if __name__ == "__main__":
    unittest.main()
