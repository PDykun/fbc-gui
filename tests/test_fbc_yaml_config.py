"""Модульные тесты для core/fbc_yaml_config.py (миграция, чтение/запись config.yaml, atomic_write_text, очистка temp)."""

import os
import stat
import tempfile
import time
import unittest

from ruamel.yaml import YAML

from core.fbc_yaml_config import (
    atomic_write_text,
    cleanup_stale_temp_dirs,
    migrate_fbc_config_192,
    migrate_fbc_config_211,
    sync_settings_from_fbc_config,
    update_fbc_config_file,
)


def _load_yaml(path):
    yaml = YAML()
    with open(path, encoding="utf-8") as fh:
        return yaml.load(fh)


class TestFbcYamlConfig(unittest.TestCase):
    def test_migrate_fbc_config_211_moves_markdown_and_adds_new_sections(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = os.path.join(td, "config.yaml")
            css = os.path.join(td, "ebook_styles.css")
            open(css, "w", encoding="utf-8").close()

            legacy_yaml = (
                "document:\n"
                "  stylesheet_path: \"/old/abs/path/ebook_styles.css\"\n"
                "  output_name_template: |\n"
                "    {{ replace \"\\\" \"_\" .Title }}\n"
                "  images:\n"
                "    remove_transparency: false\n"
                "    scale_factor: 1.0\n"
                "    markdown: embed\n"
                "  footnotes:\n"
                "    mode: float\n"
            )
            with open(cfg, "w", encoding="utf-8") as fh:
                fh.write(legacy_yaml)

            self.assertIs(migrate_fbc_config_192, migrate_fbc_config_211)
            self.assertTrue(migrate_fbc_config_211(cfg, css))

            data = _load_yaml(cfg)
            doc = data["document"]
            images = doc["images"]
            self.assertNotIn("markdown", images)
            self.assertEqual(doc["markdown"]["images"], "embed")
            self.assertEqual(images["rasterize_svg"], False)
            self.assertEqual(images["raster_format"], "auto")
            self.assertEqual(images["fit_to_screen"], False)
            self.assertEqual(images["baseline_jpeg"], False)
            self.assertEqual(images["grayscale"], "none")
            self.assertEqual(doc["kfx"]["compression"], "none")
            self.assertEqual(doc["azw3"]["compression"], "standard")
            self.assertEqual(doc["azw3"]["apnx"], "none")
            self.assertEqual(doc["stylesheet_path"], "ebook_styles.css")
            self.assertIn('replace "\\\\" ', doc["output_name_template"])

            # Отсутствующий файл возвращает False
            self.assertFalse(migrate_fbc_config_211(os.path.join(td, "missing.yaml"), css))

    def test_update_and_sync_fbc_config_roundtrip_and_clamping(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = os.path.join(td, "config.yaml")
            css = os.path.join(td, "ebook_styles.css")
            with open(cfg, "w", encoding="utf-8") as fh:
                fh.write("document:\n  fix_zip: false\n")

            app_settings = {
                "remove_transparency": "true",
                "rasterize_svg": "true",
                "raster_format": "png",
                "image_scale_factor": "9.5",  # clamps to 4.0
                "fit_to_screen": "true",
                "baseline_jpeg": "true",
                "grayscale": "luminance",
                "optimize_images": "false",
                "jpeg_quality_level": "82",
                "screen_width": "100",  # clamps to 200
                "screen_height": "1448",
                "screen_dpi": "50",  # clamps to 72
                "cover_generate": "true",
                "cover_resize": "stretch",
                "kfx_compression": "fast",
                "azw3_compression": "none",
                "azw3_apnx": "eink",
                "markdown_images": "link",
                "footnotes_mode": "floatRenumbered",
                "annotation_enable": "false",
                "annotation_in_toc": "true",
                "toc_page_placement": "before",
                "toc_include_untitled": "true",
                "page_map_enable": "false",
                "page_map_size": "50000",  # clamps to 20000
                "page_map_adobe_de": "true",
                "dropcaps_enable": "false",
                "text_transform_speech": "true",
                "text_transform_dashes": "true",
                "text_transform_dialogue": "false",
                "meta_transliterate": "true",
                "fix_zip": "true",
                "open_from_cover": "false",
                "toc_type": "flat",
                "file_name_transliterate": "true",
                "insert_soft_hyphen": "true",
                "filename_mode": "custom",
                "filename_tokens": ["{author}", " - ", "{title}"],
                "title_template_mode": "custom",
                "title_template_tokens": ["{title}"],
            }

            self.assertTrue(update_fbc_config_file(cfg, css, app_settings))

            loaded = {}
            sync_settings_from_fbc_config(cfg, loaded)

            self.assertEqual(loaded["remove_transparency"], "true")
            self.assertEqual(loaded["rasterize_svg"], "true")
            self.assertEqual(loaded["raster_format"], "png")
            self.assertEqual(loaded["image_scale_factor"], "4.0")
            self.assertEqual(loaded["fit_to_screen"], "true")
            self.assertEqual(loaded["baseline_jpeg"], "true")
            self.assertEqual(loaded["grayscale"], "luminance")
            self.assertEqual(loaded["optimize_images"], "false")
            self.assertEqual(loaded["jpeg_quality_level"], "82")
            self.assertEqual(loaded["screen_width"], "200")
            self.assertEqual(loaded["screen_height"], "1448")
            self.assertEqual(loaded["screen_dpi"], "72")
            self.assertEqual(loaded["cover_generate"], "true")
            self.assertEqual(loaded["cover_resize"], "stretch")
            self.assertEqual(loaded["kfx_compression"], "fast")
            self.assertEqual(loaded["azw3_compression"], "none")
            self.assertEqual(loaded["azw3_apnx"], "eink")
            self.assertEqual(loaded["markdown_images"], "link")
            self.assertEqual(loaded["footnotes_mode"], "floatRenumbered")
            self.assertEqual(loaded["annotation_enable"], "false")
            self.assertEqual(loaded["annotation_in_toc"], "true")
            self.assertEqual(loaded["toc_page_placement"], "before")
            self.assertEqual(loaded["toc_include_untitled"], "true")
            self.assertEqual(loaded["page_map_enable"], "false")
            self.assertEqual(loaded["page_map_size"], "20000")
            self.assertEqual(loaded["page_map_adobe_de"], "true")
            self.assertEqual(loaded["dropcaps_enable"], "false")
            self.assertEqual(loaded["text_transform_speech"], "true")
            self.assertEqual(loaded["text_transform_dashes"], "true")
            self.assertEqual(loaded["text_transform_dialogue"], "false")
            self.assertEqual(loaded["meta_transliterate"], "true")
            self.assertEqual(loaded["fix_zip"], "true")
            self.assertEqual(loaded["open_from_cover"], "false")
            self.assertEqual(loaded["toc_type"], "flat")
            self.assertEqual(loaded["file_name_transliterate"], "true")
            self.assertEqual(loaded["insert_soft_hyphen"], "true")

            # Несуществующий config.yaml -> False
            self.assertFalse(update_fbc_config_file(os.path.join(td, "no.yaml"), css, app_settings))

    def test_atomic_write_text_sets_0600_for_settings_json_on_posix(self):
        with tempfile.TemporaryDirectory() as td:
            settings_path = os.path.join(td, "settings.json")
            other_path = os.path.join(td, "notes.txt")
            atomic_write_text(settings_path, '{"secret": "ok"}')
            atomic_write_text(other_path, "hello")

            with open(settings_path, encoding="utf-8") as fh:
                self.assertEqual(fh.read(), '{"secret": "ok"}')
            if os.name != "nt":
                mode = stat.S_IMODE(os.stat(settings_path).st_mode)
                self.assertEqual(mode, 0o600)
                other_mode = stat.S_IMODE(os.stat(other_path).st_mode)
                self.assertEqual(other_mode, 0o644)

    def test_cleanup_stale_temp_dirs_removes_only_old_matching_dirs(self):
        with tempfile.TemporaryDirectory() as td:
            old_match = os.path.join(td, "fbc_preview_old")
            fresh_match = os.path.join(td, "fbc_preview_fresh")
            old_other = os.path.join(td, "unrelated_old")
            old_file = os.path.join(td, "fbc_preview_file.txt")
            os.makedirs(old_match)
            os.makedirs(fresh_match)
            os.makedirs(old_other)
            with open(old_file, "w", encoding="utf-8") as fh:
                fh.write("x")

            past = time.time() - 7200
            os.utime(old_match, (past, past))
            os.utime(old_other, (past, past))
            os.utime(old_file, (past, past))

            removed = cleanup_stale_temp_dirs(prefixes=("fbc_preview_",), max_age_sec=3600, temp_root=td)
            self.assertEqual(removed, 1)
            self.assertFalse(os.path.exists(old_match))
            self.assertTrue(os.path.isdir(fresh_match))
            self.assertTrue(os.path.isdir(old_other))
            self.assertTrue(os.path.isfile(old_file))

    def test_update_and_sync_document_vignettes_roundtrip_and_disable(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = os.path.join(td, "config.yaml")
            css = os.path.join(td, "ebook_styles.css")
            with open(cfg, "w", encoding="utf-8") as fh:
                fh.write("version: 1\ndocument:\n  dropcaps:\n    enable: true\n")

            # 1. Включаем пакет classic (через pack fallback при пустых слотах)
            st = {
                "vignettes_enabled": "true",
                "vignettes_pack": "classic",
                "vignettes_slots": {},
            }
            self.assertTrue(update_fbc_config_file(cfg, css, st))

            loaded = {}
            sync_settings_from_fbc_config(cfg, loaded)
            self.assertEqual(loaded["vignettes_enabled"], "true")
            self.assertEqual(loaded["vignettes_pack"], "classic")
            self.assertEqual(loaded["vignettes_slots"]["book.title_top"], "vignettes/classic_book_top.svg")
            self.assertEqual(loaded["vignettes_slots"]["chapter.end"], "vignettes/classic_end.svg")
            self.assertEqual(loaded["vignettes_slots"]["section.end"], "")

            # 2. Кастомный набор + builtin + отклонение path traversal
            st_custom = {
                "vignettes_enabled": "true",
                "vignettes_pack": "custom",
                "vignettes_slots": {
                    "book.title_top": "builtin",
                    "chapter.end": "vignettes/minimal_asterism.svg",
                    "section.end": "../evil.svg",
                },
            }
            self.assertTrue(update_fbc_config_file(cfg, css, st_custom))
            loaded2 = {}
            sync_settings_from_fbc_config(cfg, loaded2)
            self.assertEqual(loaded2["vignettes_enabled"], "true")
            self.assertEqual(loaded2["vignettes_pack"], "custom")
            self.assertEqual(loaded2["vignettes_slots"]["book.title_top"], "builtin")
            self.assertEqual(loaded2["vignettes_slots"]["chapter.end"], "vignettes/minimal_asterism.svg")
            self.assertEqual(loaded2["vignettes_slots"]["section.end"], "")

            # 3. Отключение виньеток полностью удаляет секцию document.vignettes из YAML
            st_off = {
                "vignettes_enabled": "false",
                "vignettes_pack": "classic",
                "vignettes_slots": loaded["vignettes_slots"],
            }
            self.assertTrue(update_fbc_config_file(cfg, css, st_off))
            with open(cfg, encoding="utf-8") as fh:
                yaml_text = fh.read()
            self.assertNotIn("vignettes:", yaml_text)


if __name__ == "__main__":
    unittest.main()
