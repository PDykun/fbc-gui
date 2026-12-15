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

    def test_end_to_end_fb2cng_conversion_with_vignettes_epub(self):
        import shutil
        from pathlib import Path

        from core.fbc_yaml_config import update_fbc_config_file
        from core.vignettes import VIGNETTE_PACK_CLASSIC, get_pack_slot_mapping

        repo_root = Path(__file__).resolve().parent.parent
        fbc_bin = repo_root / ("fbc.exe" if os.name == "nt" else "fbc")
        if not fbc_bin.is_file():
            self.skipTest("Local fb2cng binary not present")

        sample_fb2 = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">'
            "<description><title-info>"
            "<genre>prose_classic</genre>"
            "<author><first-name>Иван</first-name><last-name>Тестов</last-name></author>"
            "<book-title>Книга с виньетками</book-title>"
            "<lang>ru</lang>"
            "</title-info></description>"
            "<body><title><p>Книга с виньетками</p></title>"
            "<section><title><p>Глава 1</p></title>"
            "<p>Первый абзац тестовой книги для проверки встроенных виньеток.</p>"
            "</section></body></FictionBook>"
        )

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            cfg_path = tmp_path / "config.yaml"
            css_path = tmp_path / "ebook_styles.css"
            shutil.copy2(repo_root / "config.yaml", cfg_path)
            shutil.copy2(repo_root / "ebook_styles.css", css_path)
            shutil.copytree(repo_root / "vignettes", tmp_path / "vignettes")

            app_settings = {
                "vignettes_enabled": "true",
                "vignettes_pack": VIGNETTE_PACK_CLASSIC,
                "vignettes_slots": get_pack_slot_mapping(VIGNETTE_PACK_CLASSIC),
            }
            self.assertTrue(update_fbc_config_file(str(cfg_path), str(css_path), app_settings))

            fb2_path = tmp_path / "sample.fb2"
            fb2_path.write_text(sample_fb2, encoding="utf-8")
            out_dir = tmp_path / "out"
            out_dir.mkdir()

            created = convert_book_file(
                str(fbc_bin),
                str(cfg_path),
                str(tmp_path),
                {"path": str(fb2_path), "meta": {"title": "Книга с виньетками", "author": "Тестов Иван"}},
                str(out_dir),
                "epub3",
                None,
            )
            epub_files = [p for p in created if p.lower().endswith(".epub")]
            self.assertEqual(len(epub_files), 1)
            with zipfile.ZipFile(epub_files[0], "r") as zf:
                names = zf.namelist()
            svg_entries = [n for n in names if n.lower().endswith(".svg")]
            self.assertGreaterEqual(len(svg_entries), 1, msg=f"Expected SVG vignettes in EPUB, got: {names}")


if __name__ == "__main__":
    unittest.main()
