"""Регрессионные тесты очистки временных CBR-файлов и отмены распаковки (Wave 2: F-22, F-23)."""

import os
import tempfile
import unittest
from unittest.mock import patch

from core.comic_converter import convert_comic_file


class TestComicCbrCleanup(unittest.TestCase):
    def test_cbr_temp_file_cleaned_up_when_convert_cbr_to_cbz_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            src_cbr = os.path.join(tmp, "broken.cbr")
            with open(src_cbr, "wb") as fh:
                fh.write(b"Rar!\x1a\x07\x00not-a-valid-rar")
            out_dir = os.path.join(tmp, "out")
            os.makedirs(out_dir, exist_ok=True)

            created_tmps: list[str] = []
            orig_mkstemp = tempfile.mkstemp

            def _track_mkstemp(*args, **kwargs):
                fd, path = orig_mkstemp(*args, **kwargs)
                if os.path.basename(path).startswith("fbc_cbr_src_"):
                    created_tmps.append(path)
                return fd, path

            data = {
                "path": src_cbr,
                "meta": {"title": "Broken CBR"},
                "source_format": "CBR",
            }
            with (
                patch("core.comic_converter.tempfile.mkstemp", side_effect=_track_mkstemp),
                patch("core.comic_rar.is_zip_renamed_as_cbr", return_value=False),
                patch("core.comic_rar.convert_cbr_to_cbz", side_effect=RuntimeError("unrar failed")),
            ):
                with self.assertRaises(RuntimeError):
                    convert_comic_file(data, out_dir, "epub3")

            self.assertEqual(len(created_tmps), 1)
            self.assertFalse(
                os.path.exists(created_tmps[0]),
                f"Orphaned temp CBZ file left behind: {created_tmps[0]}",
            )


if __name__ == "__main__":
    unittest.main()
