import json
import os
import shutil
import tempfile
import time
import unittest

from core.i18n import tr
from core.migrations import (
    MAX_BACKUP_BUILDS,
    MIGRATION_STATE_FILENAME,
    load_migration_state,
    rotate_migration_backups,
    run_startup_migrations,
    three_way_merge_dicts,
)

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASE_CONFIG_YAML = os.path.join(PROJECT_ROOT, "config.yaml")
BASE_CSS_PATH = os.path.join(PROJECT_ROOT, "ebook_styles.css")


def _write_json(path: str, data: dict) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)


def _read_json(path: str) -> dict:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


class TestMigrations(unittest.TestCase):
    def test_three_way_merge_dicts_handles_add_update_preserve_and_conflict(self):
        base = {
            "grayscale": "none",
            "jpeg_quality_level": "95",
            "footnotes_mode": "float",
            "css_ui_state": {
                "h1_cl": "black",
                "img_cap_sz": "85%",
            },
        }
        local = {
            "grayscale": "none",  # не трогал пользователь -> должно обновиться до luma
            "jpeg_quality_level": "80",  # правил пользователь, эталон не менялся -> оставить 80
            "footnotes_mode": "default",  # правил пользователь И эталон изменился -> конфликт, оставить default
            "css_ui_state": {
                "h1_cl": "#222222",  # правил пользователь -> оставить
                "img_cap_sz": "85%",  # не трогал, эталон сменил на 80% -> обновить
            },
        }
        target = {
            "grayscale": "luma",
            "jpeg_quality_level": "95",
            "footnotes_mode": "floatRenumbered",
            "fit_to_screen": "true",  # новый ключ -> добавить
            "css_ui_state": {
                "h1_cl": "black",
                "img_cap_sz": "80%",
                "base_font_size": "default",  # новый вложенный ключ -> добавить
            },
        }

        merged, added, updated, conflicts = three_way_merge_dicts(base, local, target)
        self.assertEqual(merged["grayscale"], "luma")
        self.assertEqual(merged["jpeg_quality_level"], "80")
        self.assertEqual(merged["footnotes_mode"], "default")
        self.assertEqual(merged["fit_to_screen"], "true")
        self.assertEqual(merged["css_ui_state"]["h1_cl"], "#222222")
        self.assertEqual(merged["css_ui_state"]["img_cap_sz"], "80%")
        self.assertEqual(merged["css_ui_state"]["base_font_size"], "default")

        self.assertIn("fit_to_screen", added)
        self.assertIn("css_ui_state.base_font_size", added)
        self.assertIn("grayscale", updated)
        self.assertIn("css_ui_state.img_cap_sz", updated)
        self.assertIn("footnotes_mode", conflicts)

    def test_fresh_install_copies_builtins_without_user_visible_migration_toast(self):
        with tempfile.TemporaryDirectory() as td:
            bundled = os.path.join(td, "presets_defaults")
            presets = os.path.join(td, "presets")
            _write_json(
                os.path.join(bundled, "Kindle_Scribe.fbcpreset.json"),
                {
                    "schema_version": 1,
                    "name": "Kindle Scribe",
                    "settings": {
                        "device_profile": "kindle_scribe_2024",
                        "output_format": "kfx",
                        "grayscale": "luma",
                        "image_color_profile": "eink_bw",
                    },
                    "css_content": "p { text-align: justify; }",
                },
            )

            report = run_startup_migrations(td, bundled, presets, current_build=284)
            self.assertEqual(report.copied_presets, ["Kindle Scribe"])
            self.assertFalse(report.has_user_visible_changes())
            self.assertTrue(os.path.isfile(os.path.join(td, MIGRATION_STATE_FILENAME)))
            self.assertEqual(load_migration_state(td)["last_migrated_build"], 284)

    def test_builtin_preset_3way_upgrade_across_builds_preserves_user_edits_and_updates_defaults(self):
        with tempfile.TemporaryDirectory() as td:
            bundled = os.path.join(td, "presets_defaults")
            presets = os.path.join(td, "presets")
            preset_fname = "Kindle_Scribe.fbcpreset.json"

            # Релиз 1 (build 284): ставим исходный эталон
            _write_json(
                os.path.join(bundled, preset_fname),
                {
                    "schema_version": 1,
                    "name": "Kindle Scribe",
                    "settings": {
                        "device_profile": "kindle_scribe_2024",
                        "output_format": "kfx",
                        "jpeg_quality_level": "95",
                        "grayscale": "luma",
                        "image_color_profile": "eink_bw",
                        "css_ui_state": {
                            "h1_cl": "black",
                            "img_cap_sz": "85%",
                        },
                    },
                    "css_content": "p { text-align: justify; }",
                },
            )
            run_startup_migrations(td, bundled, presets, current_build=284)

            # Пользователь меняет jpeg_quality_level и h1_cl (остальные ключи и CSS не трогает)
            user_fp = os.path.join(presets, preset_fname)
            user_data = _read_json(user_fp)
            user_data["settings"]["jpeg_quality_level"] = "82"
            user_data["settings"]["css_ui_state"]["h1_cl"] = "#333333"
            _write_json(user_fp, user_data)

            # Релиз 2 (build 285): в эталоне поменялся img_cap_sz, добавлен fit_to_screen и обновлён CSS
            _write_json(
                os.path.join(bundled, preset_fname),
                {
                    "schema_version": 1,
                    "name": "Kindle Scribe",
                    "settings": {
                        "device_profile": "kindle_scribe_2024",
                        "output_format": "kfx",
                        "jpeg_quality_level": "95",
                        "grayscale": "luma",
                        "fit_to_screen": "true",
                        "image_color_profile": "eink_bw",
                        "css_ui_state": {
                            "h1_cl": "black",
                            "img_cap_sz": "80%",
                            "base_font_size": "default",
                        },
                    },
                    "css_content": "p { text-align: justify; line-height: 115%; }",
                },
            )

            report2 = run_startup_migrations(td, bundled, presets, current_build=285)
            self.assertTrue(report2.has_user_visible_changes())
            self.assertTrue(os.path.isdir(report2.backup_dir))

            upgraded = _read_json(user_fp)
            # Пользовательские правки сохранены
            self.assertEqual(upgraded["settings"]["jpeg_quality_level"], "82")
            self.assertEqual(upgraded["settings"]["css_ui_state"]["h1_cl"], "#333333")
            # Новые ключи и исправленные дефолты эталона применились
            self.assertEqual(upgraded["settings"]["fit_to_screen"], "true")
            self.assertEqual(upgraded["settings"]["css_ui_state"]["img_cap_sz"], "80%")
            self.assertEqual(upgraded["settings"]["css_ui_state"]["base_font_size"], "default")
            # Нетронутый CSS обновился
            self.assertEqual(upgraded["css_content"], "p { text-align: justify; line-height: 115%; }")

            # Повторный запуск на build 285 — строго no-op
            report3 = run_startup_migrations(td, bundled, presets, current_build=285)
            self.assertFalse(report3.has_user_visible_changes())

            # Проверяем форматирование Toast и отчёта «Подробнее»
            self.assertTrue(report2.format_summary(tr))
            details_txt = report2.format_details(tr)
            self.assertIn("Kindle Scribe", details_txt)

    def test_custom_css_preserved_on_3way_upgrade(self):
        with tempfile.TemporaryDirectory() as td:
            bundled = os.path.join(td, "presets_defaults")
            presets = os.path.join(td, "presets")
            fname = "PocketBook.fbcpreset.json"

            _write_json(
                os.path.join(bundled, fname),
                {
                    "schema_version": 1,
                    "name": "PocketBook",
                    "settings": {"output_format": "epub3", "grayscale": "luma", "image_color_profile": "eink_bw"},
                    "css_content": "body { color: black; }",
                },
            )
            run_startup_migrations(td, bundled, presets, current_build=284)

            user_fp = os.path.join(presets, fname)
            user_data = _read_json(user_fp)
            user_data["css_content"] = "body { color: #111; /* custom */ }"
            _write_json(user_fp, user_data)

            _write_json(
                os.path.join(bundled, fname),
                {
                    "schema_version": 1,
                    "name": "PocketBook",
                    "settings": {"output_format": "epub3", "grayscale": "luma", "image_color_profile": "eink_bw"},
                    "css_content": "body { color: black; line-height: 120%; }",
                },
            )
            report = run_startup_migrations(td, bundled, presets, current_build=285)
            self.assertEqual(_read_json(user_fp)["css_content"], "body { color: #111; /* custom */ }")
            self.assertIn("css_content", report.active_entries()[0].conflict_keys)

    def test_bw_grayscale_migration_upgrades_custom_presets_settings_and_config_leaving_color_intact(self):
        with tempfile.TemporaryDirectory() as td:
            bundled = os.path.join(td, "presets_defaults")
            presets = os.path.join(td, "presets")
            os.makedirs(bundled, exist_ok=True)
            os.makedirs(presets, exist_ok=True)

            # Личный ч/б пресет пользователя со старым grayscale='none' и неполным css_ui_state
            custom_bw_fp = os.path.join(presets, "My_Scribe.fbcpreset.json")
            _write_json(
                custom_bw_fp,
                {
                    "schema_version": 1,
                    "name": "My Scribe",
                    "settings": {
                        "device_profile": "kindle_scribe_2024",
                        "output_format": "kfx",
                        "jpeg_quality_level": "77",
                        "grayscale": "none",
                        "image_color_profile": "eink_bw",
                        "css_ui_state": {"h1_cl": "#222222"},
                    },
                    "css_content": "p {}",
                },
            )

            # Личный цветной пресет пользователя — grayscale должен остаться 'none'
            custom_color_fp = os.path.join(presets, "My_Kobo_Colour.fbcpreset.json")
            _write_json(
                custom_color_fp,
                {
                    "schema_version": 1,
                    "name": "My Kobo Colour",
                    "settings": {
                        "device_profile": "kobo",
                        "output_format": "kepub3",
                        "grayscale": "none",
                        "image_color_profile": "eink_kaleido3",
                    },
                    "css_content": "p {}",
                },
            )

            settings_fp = os.path.join(td, "settings.json")
            _write_json(
                settings_fp,
                {
                    "device_profile": "kindle_scribe_2024",
                    "image_color_profile": "eink_bw",
                    "grayscale": "none",
                    "theme": "Modern",
                },
            )
            cfg_fp = os.path.join(td, "config.yaml")
            shutil.copy2(BASE_CONFIG_YAML, cfg_fp)

            report = run_startup_migrations(
                td,
                bundled,
                presets,
                settings_path=settings_fp,
                fbc_config_path=cfg_fp,
                css_path=BASE_CSS_PATH,
                current_build=284,
            )
            self.assertTrue(report.has_user_visible_changes())
            self.assertIn("284_bw_grayscale_luma", report.applied_migrations)

            bw_after = _read_json(custom_bw_fp)
            self.assertEqual(bw_after["settings"]["grayscale"], "luma")
            self.assertEqual(bw_after["settings"]["jpeg_quality_level"], "77")
            self.assertEqual(bw_after["settings"]["screen_width"], "1860")  # обогащено из DEVICE_PROFILES
            self.assertEqual(bw_after["settings"]["css_ui_state"]["h1_cl"], "#222222")
            self.assertIn("base_font_size", bw_after["settings"]["css_ui_state"])

            color_after = _read_json(custom_color_fp)
            self.assertEqual(color_after["settings"]["grayscale"], "none")

            self.assertEqual(_read_json(settings_fp)["grayscale"], "luma")
            with open(cfg_fp, encoding="utf-8") as fh:
                self.assertIn("grayscale: luma", fh.read())

            # Повторный запуск: если пользователь вручную вернул grayscale='none', миграция больше не перезапишет!
            st_manual = _read_json(settings_fp)
            st_manual["grayscale"] = "none"
            _write_json(settings_fp, st_manual)
            report2 = run_startup_migrations(
                td,
                bundled,
                presets,
                settings_path=settings_fp,
                fbc_config_path=cfg_fp,
                css_path=BASE_CSS_PATH,
                current_build=284,
            )
            self.assertFalse(report2.has_user_visible_changes())
            self.assertEqual(_read_json(settings_fp)["grayscale"], "none")

    def test_backup_rotation_keeps_latest_builds(self):
        with tempfile.TemporaryDirectory() as td:
            backups_root = os.path.join(td, "backups")
            os.makedirs(backups_root, exist_ok=True)
            for idx in range(MAX_BACKUP_BUILDS + 3):
                d = os.path.join(backups_root, f"build_{270 + idx}_to_{271 + idx}")
                os.makedirs(d, exist_ok=True)
                ts = time.time() - (100 - idx * 10)
                os.utime(d, (ts, ts))

            rotate_migration_backups(backups_root, max_keep=MAX_BACKUP_BUILDS)
            remaining = sorted(os.listdir(backups_root))
            self.assertEqual(len(remaining), MAX_BACKUP_BUILDS)

    def test_383_online_libraries_default_path_template_migration_updates_legacy_preserves_custom_and_runs_once(self):
        from core.config import DEFAULT_ONLINE_PATH_TEMPLATE, LEGACY_DEFAULT_ONLINE_PATH_TEMPLATE

        with tempfile.TemporaryDirectory() as td:
            bundled = os.path.join(td, "presets_defaults")
            presets = os.path.join(td, "presets")
            os.makedirs(bundled, exist_ok=True)
            os.makedirs(presets, exist_ok=True)

            settings_fp = os.path.join(td, "settings.json")
            _write_json(
                settings_fp,
                {
                    "online_libraries_path_template": LEGACY_DEFAULT_ONLINE_PATH_TEMPLATE,
                    "online_libraries": [
                        {
                            "source_id": "local_books",
                            "provider_type": "local_folder",
                            "name": "Книги",
                            "custom_dir": "/tmp/books",
                            "path_template": LEGACY_DEFAULT_ONLINE_PATH_TEMPLATE,
                        },
                        {
                            "source_id": "custom_opds",
                            "provider_type": "opds",
                            "name": "Custom OPDS",
                            "url": "https://example.test/opds",
                            "path_template": "{author}/{title}",
                        },
                    ],
                },
            )

            report = run_startup_migrations(
                td,
                bundled,
                presets,
                settings_path=settings_fp,
                current_build=383,
            )
            self.assertIn("383_online_libraries_default_path_template", report.applied_migrations)
            self.assertTrue(report.has_user_visible_changes())

            after = _read_json(settings_fp)
            self.assertEqual(after["online_libraries_path_template"], DEFAULT_ONLINE_PATH_TEMPLATE)
            by_id = {s["source_id"]: s for s in after["online_libraries"]}
            self.assertEqual(by_id["local_books"]["path_template"], DEFAULT_ONLINE_PATH_TEMPLATE)
            self.assertEqual(by_id["custom_opds"]["path_template"], "{author}/{title}")

            # Если пользователь вручную вернул старый шаблон, повторный запуск его не перезаписывает
            after["online_libraries"][0]["path_template"] = LEGACY_DEFAULT_ONLINE_PATH_TEMPLATE
            _write_json(settings_fp, after)
            report2 = run_startup_migrations(
                td,
                bundled,
                presets,
                settings_path=settings_fp,
                current_build=383,
            )
            self.assertFalse(report2.has_user_visible_changes())
            self.assertEqual(
                _read_json(settings_fp)["online_libraries"][0]["path_template"],
                LEGACY_DEFAULT_ONLINE_PATH_TEMPLATE,
            )


if __name__ == "__main__":
    unittest.main()
