"""Локальные интеграционные проверки, требующие установленного бинарника fb2cng (fbc).

Имя файла намеренно не начинается с `test_`, чтобы `unittest discover -s tests`
в GitHub CI (где бинарник `fbc` не хранится в репозитории) проходил с 0 skipped.
Для локальной предрелизной проверки запускайте:
    .venv/bin/python -m unittest tests/local_release_checks.py -v
"""

from __future__ import annotations

import os
import tempfile
import unittest
import zipfile

from core.fb2_processor import (
    DEFAULT_FILENAME_TOKENS,
    DEFAULT_TITLE_TOKENS,
    build_fbc_output_name_template,
    convert_book_file,
    parse_metadata,
)
from tests.test_fb2_processor import VALID_FB2


class TestLocalFbcReleaseChecks(unittest.TestCase):
    def test_convert_book_file_embeds_fonts_from_base_dir(self):
        project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        fbc_bin = os.path.join(project_root, "fbc.exe" if os.name == "nt" else "fbc")
        fbc_cfg = os.path.join(project_root, "config.yaml")
        fonts_dir = os.path.join(project_root, "fonts")
        if not (os.path.isfile(fbc_bin) and os.path.isfile(fbc_cfg) and os.path.isdir(fonts_dir)):
            self.skipTest("fbc binary, config.yaml, or fonts directory not available")

        with tempfile.TemporaryDirectory() as td:
            fb2_path = os.path.join(td, "font_check.fb2")
            out_dir = os.path.join(td, "out")
            with open(fb2_path, "wb") as fh:
                fh.write(VALID_FB2)

            data = {
                "path": fb2_path,
                "display_name": "font_check.fb2",
                "meta": parse_metadata(VALID_FB2),
            }
            title_style_params = {
                "h1_sz": "150%", "h1_cl": "red", "h1_al": "center",
                "auth_sz": "110%", "auth_cl": "green", "auth_al": "center", "auth_style": "italic",
            }
            created = convert_book_file(
                fbc_bin, fbc_cfg, project_root, data, out_dir, "epub3", title_style_params
            )
            self.assertEqual(len(created), 1)
            with zipfile.ZipFile(created[0], "r") as z:
                names = z.namelist()
                embedded_fonts = [n for n in names if n.lower().endswith((".ttf", ".otf", ".woff", ".woff2"))]
                self.assertGreater(len(embedded_fonts), 0, f"No fonts embedded in EPUB: {names}")
                self.assertTrue(any("PomorskyUnicode.otf" in n for n in embedded_fonts))
                self.assertTrue(any("PT-Astra-Serif_Regular.ttf" in n for n in embedded_fonts))
                opf = z.read("OEBPS/content.opf").decode("utf-8")
                for fp in embedded_fonts:
                    self.assertIn(os.path.basename(fp), opf)

    def test_custom_filename_and_title_templates_parse_and_render_in_fbc(self):
        project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        fbc_bin = os.path.join(project_root, "fbc.exe" if os.name == "nt" else "fbc")
        if not os.path.isfile(fbc_bin):
            self.skipTest("fbc binary not available")

        out_tpl = build_fbc_output_name_template(DEFAULT_FILENAME_TOKENS)
        title_tpl = build_fbc_output_name_template(DEFAULT_TITLE_TOKENS, for_metadata_title=True)
        for tpl in (out_tpl, title_tpl):
            self.assertNotIn("-}{", tpl)
            self.assertEqual(tpl.count("{{"), tpl.count("}}"))

        with tempfile.TemporaryDirectory() as td:
            cfg_path = os.path.join(td, "config.yaml")
            fb2_path = os.path.join(td, "random_input_123.fb2")
            out_dir = os.path.join(td, "out")
            indented_out = "\n".join("    " + line for line in out_tpl.splitlines())
            indented_title = "\n".join("      " + line for line in title_tpl.splitlines())
            with open(cfg_path, "w", encoding="utf-8") as cf:
                cf.write(
                    "version: 1\n"
                    "document:\n"
                    "  output_name_template: |\n"
                    f"{indented_out}\n"
                    "  metainformation:\n"
                    "    title_template: |\n"
                    f"{indented_title}\n"
                )
            with open(fb2_path, "wb") as fh:
                fh.write(VALID_FB2)

            data = {
                "path": fb2_path,
                "display_name": "random_input_123.fb2",
                "meta": parse_metadata(VALID_FB2),
            }
            title_style_params = {
                "h1_sz": "150%", "h1_cl": "red", "h1_al": "center",
                "auth_sz": "110%", "auth_cl": "green", "auth_al": "center", "auth_style": "italic",
            }
            created = convert_book_file(
                fbc_bin, cfg_path, project_root, data, out_dir, "epub3", title_style_params
            )
            self.assertEqual(len(created), 1)
            self.assertEqual(os.path.basename(created[0]), "Толстой - (РК-02) - Война и мир.epub")
            with zipfile.ZipFile(created[0], "r") as z:
                opf = z.read("OEBPS/content.opf").decode("utf-8")
                self.assertIn("(РК - 02) Война и мир", opf)

            # Проверка книги без серии: двойной разделитель «-» не должен дублироваться
            fb2_no_ser = os.path.join(td, "no_series.fb2")
            xml_no_ser = VALID_FB2.replace('<sequence name="Русская классика" number="2"/>'.encode(), b"")
            with open(fb2_no_ser, "wb") as fh:
                fh.write(xml_no_ser)
            out_dir_ns = os.path.join(td, "out_ns")
            created_ns = convert_book_file(
                fbc_bin,
                cfg_path,
                project_root,
                {"path": fb2_no_ser, "display_name": "no_series.fb2", "meta": parse_metadata(xml_no_ser)},
                out_dir_ns,
                "epub3",
                title_style_params,
            )
            self.assertEqual(len(created_ns), 1)
            self.assertEqual(os.path.basename(created_ns[0]), "Толстой - Война и мир.epub")


if __name__ == "__main__":
    unittest.main()
