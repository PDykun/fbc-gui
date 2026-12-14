"""Чистые headless unit-тесты для core/settings_services.py (без PyQt6)."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest

from core.ai import DEFAULT_IMAGE_URLS, DEFAULT_LLM_URLS, DEFAULT_TTS_MODELS, DEFAULT_TTS_URLS
from core.config import DEVICE_PROFILES
from core.settings_services import (
    apply_ai_setting_change,
    apply_device_profile_to_settings,
    build_sync_book_metadata_map,
    collect_existing_queue_output_files,
    collect_unconverted_queue_items,
    evaluate_connected_device_compatibility,
    find_recommended_switch_target,
    is_delete_after_send_enabled,
    is_filename_transliterate_enabled,
    partition_items_for_reader_send,
    record_device_preset_binding,
    resolve_color_profile_grayscale_sync,
    resolve_device_sync_source_dir,
    should_reset_device_profile_on_format_change,
)


class TestSettingsServices(unittest.TestCase):
    def test_module_has_no_pyqt6_dependency(self) -> None:
        mod = sys.modules["core.settings_services"]
        with open(mod.__file__, encoding="utf-8") as fh:
            src = fh.read()
        self.assertNotIn("PyQt6", src)

    def test_device_profile_apply_and_format_reset(self) -> None:
        settings: dict[str, object] = {"output_format": "epub", "device_profile": "custom"}
        profile_key = next(k for k in DEVICE_PROFILES if k != "custom")
        expected_fmt = DEVICE_PROFILES[profile_key]["output_format"]

        res = apply_device_profile_to_settings(settings, f"  {profile_key.upper()}  ")
        self.assertEqual(res.profile_key, profile_key)
        self.assertIsNotNone(res.preset)
        self.assertEqual(settings["device_profile"], profile_key)
        self.assertEqual(settings["output_format"], str(expected_fmt))

        self.assertFalse(should_reset_device_profile_on_format_change(settings, str(expected_fmt)))
        other_fmt = "kepub" if expected_fmt != "kepub" else "epub"
        self.assertTrue(should_reset_device_profile_on_format_change(settings, other_fmt))

        custom_res = apply_device_profile_to_settings(settings, "custom")
        self.assertEqual(custom_res.profile_key, "custom")
        self.assertIsNone(custom_res.preset)
        self.assertFalse(should_reset_device_profile_on_format_change(settings, other_fmt))

    def test_color_profile_grayscale_sync(self) -> None:
        self.assertEqual(resolve_color_profile_grayscale_sync("eink_bw", "none"), "luma")
        self.assertIsNone(resolve_color_profile_grayscale_sync("eink_bw", "luma"))
        self.assertEqual(resolve_color_profile_grayscale_sync("eink_kaleido3", "luma"), "none")
        self.assertIsNone(resolve_color_profile_grayscale_sync("eink_kaleido3", "none"))
        self.assertIsNone(resolve_color_profile_grayscale_sync("none", "none"))

    def test_ai_setting_change_allowlist_secrets_and_provider_urls(self) -> None:
        settings: dict[str, object] = {}

        # Неизвестный ключ игнорируется
        ignored = apply_ai_setting_change(settings, "unknown_key", "val")
        self.assertFalse(ignored.changed)
        self.assertNotIn("unknown_key", settings)

        # Секреты не обрезаются по пробелам
        sec = apply_ai_setting_change(settings, "ai_llm_api_key", "  sk-secret  ")
        self.assertTrue(sec.changed)
        self.assertFalse(sec.save_immediately)
        self.assertEqual(settings["ai_llm_api_key"], "  sk-secret  ")

        # Смена провайдера LLM автоподставляет дефолтный URL, если был пустой или дефолтный
        res_llm = apply_ai_setting_change(settings, "ai_llm_provider", "openai")
        self.assertTrue(res_llm.changed)
        self.assertTrue(res_llm.save_immediately)
        self.assertTrue(res_llm.refresh_visibility)
        self.assertTrue(res_llm.refresh_ollama)
        self.assertEqual(res_llm.updated_url_field, "ai_llm_url_edit")
        self.assertEqual(settings["ai_llm_base_url"], DEFAULT_LLM_URLS["openai"])

        # Пользовательский URL не перезаписывается
        settings["ai_llm_base_url"] = "http://my-custom-host:8000/v1"
        res_custom = apply_ai_setting_change(settings, "ai_llm_provider", "ollama")
        self.assertIsNone(res_custom.updated_url_field)
        self.assertEqual(settings["ai_llm_base_url"], "http://my-custom-host:8000/v1")

        # Смена image provider и tts engine
        res_img = apply_ai_setting_change(settings, "ai_image_provider", "openai_images")
        self.assertEqual(res_img.updated_url_field, "ai_image_url_edit")
        self.assertEqual(settings["ai_image_base_url"], DEFAULT_IMAGE_URLS["openai_images"])

        res_tts = apply_ai_setting_change(settings, "ai_tts_engine", "ollama_tts")
        self.assertEqual(res_tts.updated_url_field, "ai_tts_url_edit")
        self.assertEqual(settings["ai_tts_base_url"], DEFAULT_TTS_URLS["ollama_tts"])
        self.assertEqual(res_tts.updated_model_placeholder, DEFAULT_TTS_MODELS.get("ollama_tts", ""))

        # Тумблеры сохраняются немедленно и требуют refresh_visibility
        res_toggle = apply_ai_setting_change(settings, "ai_enabled", " true ")
        self.assertTrue(res_toggle.save_immediately)
        self.assertTrue(res_toggle.refresh_visibility)
        self.assertEqual(settings["ai_enabled"], "true")

    def test_resolve_device_sync_source_dir_priority(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            custom_dir = os.path.join(tmp, "custom")
            book_dir = os.path.join(tmp, "books")
            home_dir = os.path.join(tmp, "home")
            os.makedirs(custom_dir)
            os.makedirs(book_dir)
            os.makedirs(home_dir)

            files_data = {"1": {"path": os.path.join(book_dir, "a.fb2")}}

            # save_mode == custom -> приоритет custom_output_dir
            self.assertEqual(
                resolve_device_sync_source_dir(
                    {"save_mode": "custom", "custom_output_dir": custom_dir},
                    files_data,
                    home_dir=home_dir,
                ),
                custom_dir,
            )

            # save_mode == source -> папка первой книги из очереди
            self.assertEqual(
                resolve_device_sync_source_dir(
                    {"save_mode": "source", "custom_output_dir": custom_dir},
                    files_data,
                    home_dir=home_dir,
                ),
                book_dir,
            )

            # Пустая очередь -> custom_output_dir, если это не home_dir
            self.assertEqual(
                resolve_device_sync_source_dir(
                    {"save_mode": "source", "custom_output_dir": custom_dir},
                    {},
                    home_dir=home_dir,
                ),
                custom_dir,
            )
            self.assertEqual(
                resolve_device_sync_source_dir(
                    {"save_mode": "source", "custom_output_dir": home_dir},
                    {},
                    home_dir=home_dir,
                ),
                "",
            )

    def test_sync_metadata_map_and_reader_send_partition_with_translit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src_book = os.path.join(tmp, "kniga.fb2")
            with open(src_book, "w", encoding="utf-8") as fh:
                fh.write("<FictionBook/>")
            out_translit = os.path.join(tmp, "Test.epub")
            with open(out_translit, "w", encoding="utf-8") as fh:
                fh.write("epub")
            # Сделаем выходной файл гарантированно новее исходного
            src_mtime = os.path.getmtime(src_book)
            os.utime(out_translit, (src_mtime + 10, src_mtime + 10))

            settings = {
                "output_format": "epub",
                "save_mode": "source",
                "filename_mode": "default",
                "file_name_transliterate": "true",
                "device_sync_delete_after_send": "false",
            }
            self.assertFalse(is_delete_after_send_enabled(settings))
            self.assertTrue(is_filename_transliterate_enabled(settings))

            item = {
                "path": src_book,
                "meta": {"title": "Тест", "author": "Иванов", "series": "", "serno": ""},
            }
            files_data = {"id1": item}

            meta_map = build_sync_book_metadata_map(settings, files_data)
            self.assertIn("Тест.epub", meta_map)
            self.assertIn("тест.epub", meta_map)

            # Файл уже существует с транслитерацией -> не попадает в unconverted, попадает в existing
            unconverted = collect_unconverted_queue_items(settings, files_data, "epub")
            self.assertEqual(unconverted, [])
            existing = collect_existing_queue_output_files(settings, files_data, "epub")
            self.assertEqual(existing, [out_translit])

            plan = partition_items_for_reader_send([item], settings, "epub")
            self.assertEqual(plan.pending_items, [])
            self.assertEqual(plan.existing_files, [out_translit])
            self.assertEqual(plan.source_dir, tmp)

            # При delete_after_send=true всегда отправляется на конвертацию
            settings_del = dict(settings, device_sync_delete_after_send="true")
            plan_del = partition_items_for_reader_send([item], settings_del, "epub")
            self.assertEqual(len(plan_del.pending_items), 1)
            self.assertEqual(plan_del.existing_files, [])
            self.assertEqual(collect_existing_queue_output_files(settings_del, files_data, "epub"), [])

            # Книга из библиотеки (from_library) всегда идёт в pending_items
            lib_item = {
                "path": src_book,
                "from_library": True,
                "meta": {"title": "Тест", "author": "Иванов"},
            }
            plan_lib = partition_items_for_reader_send([lib_item], settings, "epub")
            self.assertEqual(len(plan_lib.pending_items), 1)
            self.assertEqual(plan_lib.existing_files, [])

    def test_device_compatibility_and_preset_bindings(self) -> None:
        kindle = {"kind": "mtp", "name": "Kindle Scribe", "device_id": "usb:1949:0001:S1", "device_family": "kindle"}
        rm = {"kind": "remarkable", "name": "Paper Pro", "device_id": "usb:04b3:4010:R1", "device_family": "remarkable"}
        presets = [
            {"name": "Kindle Scribe KFX", "device_profile": "kindle_scribe_2025"},
            {"name": "Kindle Paperwhite", "device_profile": "kindle"},
            {"name": "reMarkable Paper Pro", "device_profile": "remarkable"},
        ]

        settings = {"device_profile": "remarkable", "device_sync_mode": "remarkable", "device_preset_bindings": {}}
        rep = evaluate_connected_device_compatibility([kindle], settings, available_presets=presets)
        self.assertEqual(rep.status, "mismatch")
        self.assertEqual(rep.reason, "profile_mismatch")
        self.assertEqual(rep.recommended_kind, "preset")
        self.assertEqual(rep.recommended_value, "Kindle Scribe KFX")

        self.assertTrue(record_device_preset_binding(settings, kindle, "Kindle Paperwhite"))
        kind, val, _lbl = find_recommended_switch_target(kindle, settings, available_presets=presets)
        self.assertEqual((kind, val), ("preset", "Kindle Paperwhite"))

        rep_both = evaluate_connected_device_compatibility([kindle, rm], settings, available_presets=presets)
        self.assertEqual(rep_both.status, "match")

        rep_reader = evaluate_connected_device_compatibility(
            [kindle, rm], settings, active_device=kindle, available_presets=presets
        )
        self.assertEqual(rep_reader.status, "mismatch")

        rep_custom = evaluate_connected_device_compatibility(
            [kindle], {"device_profile": "custom", "device_sync_mode": "mtp"}
        )
        self.assertEqual(rep_custom.status, "neutral")

        rep_custom_conflict = evaluate_connected_device_compatibility(
            [kindle], {"device_profile": "custom", "device_sync_mode": "remarkable"}
        )
        self.assertEqual(rep_custom_conflict.status, "mismatch")
        self.assertEqual(rep_custom_conflict.reason, "sync_mode_mismatch")

        rep_webdav = evaluate_connected_device_compatibility(
            [rm], {"device_profile": "remarkable", "device_sync_mode": "webdav"}
        )
        self.assertEqual(rep_webdav.status, "match")


if __name__ == "__main__":
    unittest.main()
