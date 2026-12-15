"""Unit tests for library settings export/import, legacy INPX migration, and multi-INPX dialogs."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
import zipfile
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication

from core.config import get_default_app_settings
from core.flibrary_7z import FlibraryCollectionCheckResult
from core.online_libraries import (
    AUTH_BASIC,
    AUTH_WEB_SESSION,
    PROVIDER_INPX,
    PROVIDER_INPX_7Z,
    PROVIDER_LITRES,
    PROVIDER_LOCAL_FOLDER,
    PROVIDER_OPDS,
    LibrarySourceConfig,
)
from core.online_libraries.export_import import (
    LIBRARIES_EXPORT_SCHEMA_VERSION,
    MAX_LIBRARIES_IMPORT_BYTES,
    apply_libraries_import,
    build_libraries_export_payload,
    export_libraries_config,
    parse_libraries_import_file,
)
from core.online_libraries.services import (
    is_inpx_7z_source,
    is_inpx_source,
    load_online_library_sources,
    migrate_legacy_inpx_setting,
)
from ui.dialogs.online_library_dialog import OnlineLibrarySourceDialog


class TestLibraryExportImportAndMigration(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="fbc_lib_io_")
        self.root = self._tmp.name
        self.inpx_a = os.path.join(self.root, "flibusta_zip.inpx")
        self.inpx_b = os.path.join(self.root, "flibusta_7z.inpx")
        for fp in (self.inpx_a, self.inpx_b):
            with zipfile.ZipFile(fp, "w") as zf:
                zf.writestr("fb2-0001.inp", b"")
        self.local_folder = os.path.join(self.root, "MyBooks")
        os.makedirs(self.local_folder, exist_ok=True)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_migrate_legacy_inpx_setting_idempotent(self) -> None:
        settings = get_default_app_settings()
        settings["library_inpx_path"] = self.inpx_a
        settings["online_libraries_active_source"] = "local"

        changed = migrate_legacy_inpx_setting(settings, default_name="Библиотека INPX")
        self.assertTrue(changed)
        self.assertEqual(settings["library_inpx_migrated"], "true")
        self.assertEqual(settings["online_libraries_active_source"], "inpx_default")
        sources = load_online_library_sources(settings)
        self.assertEqual(len(sources), 1)
        self.assertEqual(sources[0].source_id, "inpx_default")
        self.assertEqual(sources[0].provider_type, PROVIDER_INPX)
        self.assertEqual(sources[0].name, "flibusta_zip")
        self.assertEqual(sources[0].custom_dir, self.inpx_a)
        self.assertTrue(is_inpx_source(sources[0]))
        self.assertFalse(is_inpx_7z_source(sources[0]))

        # Repeated migration is a no-op
        self.assertFalse(migrate_legacy_inpx_setting(settings))
        self.assertEqual(len(load_online_library_sources(settings)), 1)

    def test_export_strips_secrets_and_import_merge_vs_replace(self) -> None:
        settings = get_default_app_settings()
        src_inpx = LibrarySourceConfig(
            source_id="inpx_zip",
            provider_type=PROVIDER_INPX,
            name="Флибуста ZIP",
            custom_dir=self.inpx_a,
        )
        src_7z = LibrarySourceConfig(
            source_id="inpx_7z",
            provider_type=PROVIDER_INPX_7Z,
            name="FLibrary 7z",
            custom_dir=self.inpx_b,
            seven_zip_path="/usr/local/bin/7zz",
        )
        src_litres = LibrarySourceConfig(
            source_id="litres_1",
            provider_type=PROVIDER_LITRES,
            name="Мой Литрес",
            auth_type=AUTH_WEB_SESSION,
        )
        src_opds = LibrarySourceConfig(
            source_id="opds_1",
            provider_type=PROVIDER_OPDS,
            name="Домашний OPDS",
            url="https://opds.example.test/feed",
            auth_type=AUTH_BASIC,
            username="reader",
        )
        raw_sources = [s.to_dict() for s in (src_inpx, src_7z, src_litres, src_opds)]
        # Inject synthetic secret fields to verify they are strictly stripped
        raw_sources[2]["password"] = "secret_pw"
        raw_sources[2]["token"] = "secret_tok"
        raw_sources[3]["cookie"] = "SID=123"
        settings["online_libraries"] = raw_sources
        settings["library_metadata_policy"] = "file_priority"
        settings["online_libraries_path_template"] = "{author}/{title}"

        payload = build_libraries_export_payload(settings)
        self.assertEqual(payload["schema_version"], LIBRARIES_EXPORT_SCHEMA_VERSION)
        self.assertEqual(len(payload["sources"]), 4)
        dumped_str = json.dumps(payload, ensure_ascii=False)
        for forbidden in ("secret_pw", "secret_tok", "SID=123"):
            self.assertNotIn(forbidden, dumped_str)

        export_path = os.path.join(self.root, "libraries_export.json")
        exported_count = export_libraries_config(export_path, settings)
        self.assertEqual(exported_count, 4)
        self.assertTrue(os.path.isfile(export_path))

        # Parse preview detects network sources needing re-auth
        preview = parse_libraries_import_file(export_path)
        self.assertEqual(len(preview.sources), 4)
        self.assertEqual(list(preview.missing_paths), [])
        self.assertEqual(list(preview.reauth_sources), ["Мой Литрес", "Домашний OPDS"])

        # Apply in merge mode onto target settings with an existing local folder
        target = get_default_app_settings()
        existing_folder = LibrarySourceConfig(
            source_id="folder_existing",
            provider_type=PROVIDER_LOCAL_FOLDER,
            name="Комиксы",
            custom_dir=self.local_folder,
        )
        target["online_libraries"] = [existing_folder.to_dict()]
        summary_merge = apply_libraries_import(target, preview, mode="merge")
        self.assertEqual(summary_merge.added, 4)
        self.assertEqual(summary_merge.updated, 0)
        self.assertEqual(summary_merge.total, 5)
        self.assertEqual(target["library_metadata_policy"], "file_priority")
        self.assertEqual(target["online_libraries_path_template"], "{author}/{title}")

        # Re-merging updates existing IDs without duplicating
        summary_merge2 = apply_libraries_import(target, preview, mode="merge")
        self.assertEqual(summary_merge2.added, 0)
        self.assertEqual(summary_merge2.updated, 4)
        self.assertEqual(summary_merge2.total, 5)

        # Replace mode replaces entire list
        summary_replace = apply_libraries_import(target, preview, mode="replace")
        self.assertEqual(summary_replace.added, 4)
        self.assertEqual(summary_replace.total, 4)
        ids_after = [s.source_id for s in load_online_library_sources(target)]
        self.assertNotIn("folder_existing", ids_after)
        self.assertIn("inpx_7z", ids_after)

    def test_parse_import_warns_missing_paths_and_rejects_oversized_or_bad_schema(self) -> None:
        missing_inpx = os.path.join(self.root, "nonexistent.inpx")
        bad_path_file = os.path.join(self.root, "missing_paths.json")
        with open(bad_path_file, "w", encoding="utf-8") as fh:
            json.dump(
                {
                    "schema_version": 1,
                    "sources": [
                        {
                            "source_id": "inpx_missing",
                            "provider_type": PROVIDER_INPX_7Z,
                            "name": "Отсутствующий 7z",
                            "custom_dir": missing_inpx,
                        }
                    ],
                },
                fh,
            )
        prev = parse_libraries_import_file(bad_path_file)
        self.assertEqual(len(prev.sources), 1)
        self.assertEqual(len(prev.missing_paths), 1)
        self.assertEqual(prev.missing_paths[0][0], "Отсутствующий 7z")

        # Unsupported future schema version
        bad_schema = os.path.join(self.root, "bad_schema.json")
        with open(bad_schema, "w", encoding="utf-8") as fh:
            json.dump({"schema_version": 999, "sources": []}, fh)
        with self.assertRaises(ValueError):
            parse_libraries_import_file(bad_schema)

        # Oversized file guard
        oversized = os.path.join(self.root, "oversized.json")
        with open(oversized, "wb") as fh:
            fh.write(b"{}" + b" " * (MAX_LIBRARIES_IMPORT_BYTES + 16))
        with self.assertRaises(ValueError):
            parse_libraries_import_file(oversized)


class TestMultiInpxSourceDialog(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="fbc_inpx_dlg_")
        self.root = self._tmp.name
        self.inpx_file = os.path.join(self.root, "collection.inpx")
        with zipfile.ZipFile(self.inpx_file, "w") as zf:
            zf.writestr("fb2-0001.inp", b"")

    def tearDown(self) -> None:
        from PyQt6.QtCore import QEvent

        self._app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self._app.processEvents()
        self._tmp.cleanup()

    def test_dialog_inpx_and_inpx_7z_validation_and_custom_name(self) -> None:
        dlg = OnlineLibrarySourceDialog(None, existing_ids=set())
        try:
            # Select INPX (ZIP)
            idx_inpx = dlg.provider_combo.findData(PROVIDER_INPX)
            self.assertGreaterEqual(idx_inpx, 0)
            dlg.provider_combo.setCurrentIndex(idx_inpx)
            self.assertFalse(dlg.storage_dir_row.isHidden())
            self.assertTrue(dlg.seven_zip_row.isHidden())

            # Empty INPX path fails
            dlg.name_edit.setText("Моя Флибуста")
            dlg.storage_dir_edit.setText("")
            src, _sec = dlg._collect_and_validate()
            self.assertIsNone(src)

            # Valid INPX succeeds with custom name
            dlg.storage_dir_edit.setText(self.inpx_file)
            src, sec = dlg._collect_and_validate()
            self.assertIsNotNone(src)
            assert src is not None
            self.assertEqual(src.provider_type, PROVIDER_INPX)
            self.assertEqual(src.name, "Моя Флибуста")
            self.assertEqual(src.custom_dir, self.inpx_file)
            self.assertEqual(sec, "")

            # Select FLibrary 7z -> 7z path row becomes visible
            idx_7z = dlg.provider_combo.findData(PROVIDER_INPX_7Z)
            self.assertGreaterEqual(idx_7z, 0)
            dlg.provider_combo.setCurrentIndex(idx_7z)
            self.assertFalse(dlg.storage_dir_row.isHidden())
            self.assertFalse(dlg.seven_zip_row.isHidden())

            dlg.name_edit.setText("FLibrary 7z Основная")
            dlg.storage_dir_edit.setText(self.inpx_file)
            dlg.seven_zip_edit.setText("/opt/homebrew/bin/7zz")
            src7z, _sec7z = dlg._collect_and_validate()
            self.assertIsNotNone(src7z)
            assert src7z is not None
            self.assertEqual(src7z.provider_type, PROVIDER_INPX_7Z)
            self.assertEqual(src7z.name, "FLibrary 7z Основная")
            self.assertEqual(src7z.seven_zip_path, "/opt/homebrew/bin/7zz")

            # Check collection button invokes check_flibrary_collection
            fake_check = FlibraryCollectionCheckResult(
                ok=True,
                inpx_exists=True,
                seven_zip_path="/opt/homebrew/bin/7zz",
                archives_7z_count=2,
                covers_zip_count=2,
                images_zip_count=1,
                jxl_available=True,
                summary="7z: 7zz, .7z: 2, covers: 2, images: 1, JXL: OK",
            )
            with mock.patch(
                "ui.dialogs.online_library_dialog.check_flibrary_collection",
                return_value=fake_check,
            ):
                dlg._on_test_connection()
                if dlg._test_worker is not None:
                    dlg._test_worker.wait(3000)
                self._app.processEvents()
                self.assertIn("2", dlg.status_lbl.text())
        finally:
            dlg.close()
            dlg.deleteLater()
            self._app.processEvents()


if __name__ == "__main__":
    unittest.main()
