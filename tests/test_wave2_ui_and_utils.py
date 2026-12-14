"""Регрессионные тесты экранирования autostart, CSV-инъекций, NFC-нормализации и диалогов (F-34, F-44, F-47)."""

from __future__ import annotations

import csv
import os
import tempfile
import unicodedata
import unittest

from core.autostart import format_windows_run_command
from core.fs_utils import normalize_nfc, split_ebook_ext
from core.user_state import UserStateStore


class TestWave2UtilsAndSecurity(unittest.TestCase):
    """F-44 и F-47: NFC-нормализация, экранирование Windows Run и защита CSV от формульных инъекций."""

    def test_format_windows_run_command_escapes_backslashes_and_quotes(self) -> None:
        cmd = format_windows_run_command([r'C:\Program Files\FBC GUI\fbc.exe', r'arg "quoted"\tail\\', "--minimized"])
        self.assertIn(r'"C:\Program Files\FBC GUI\fbc.exe"', cmd)
        self.assertIn(r'"arg \"quoted\"\tail\\\\"', cmd)
        self.assertTrue(cmd.endswith("--minimized"))

    def test_export_csv_neutralizes_formula_injection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "user_state.db")
            csv_path = os.path.join(tmp, "export.csv")
            store = UserStateStore(db_path)
            try:
                store.set_status("inpx:1", "read")
                store.set_rating("inpx:1", 5)
                store.set_note("inpx:1", "=CMD|' /C calc'!A0")
                count = store.export_csv(
                    csv_path,
                    metadata_resolver=lambda _keys: {
                        "inpx:1": {
                            "title": "+SUM(1,2)",
                            "author": "@HYPERLINK()",
                            "series": "-1+1",
                            "serno": "1",
                        }
                    },
                )
            finally:
                store.close()

            self.assertEqual(count, 1)
            with open(csv_path, encoding="utf-8", newline="") as fh:
                rows = list(csv.reader(fh))
            self.assertEqual(len(rows), 2)
            row = rows[1]
            self.assertTrue(row[0].startswith("'+SUM"))
            self.assertTrue(row[1].startswith("'@HYPERLINK"))
            self.assertTrue(row[2].startswith("'-1+1"))
            self.assertTrue(row[8].startswith("'=CMD"))

    def test_normalize_nfc_and_split_ebook_ext_on_nfd_filename(self) -> None:
        nfd_name = unicodedata.normalize("NFD", "Ёжик в тумане.fb2.zip")
        nfc_name = unicodedata.normalize("NFC", "Ёжик в тумане.fb2.zip")
        self.assertNotEqual(nfd_name, nfc_name)
        self.assertEqual(normalize_nfc(nfd_name), nfc_name)
        stem, ext = split_ebook_ext(nfd_name)
        self.assertEqual(stem, unicodedata.normalize("NFC", "Ёжик в тумане"))
        self.assertEqual(ext, ".fb2.zip")


if __name__ == "__main__":
    unittest.main()
