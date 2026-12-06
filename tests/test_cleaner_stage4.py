"""Тесты Этапа 4: менеджер пользовательских правил Чистильщика и интеграция Auto-Clean / Auto-Typography в Watch Folder."""

import json
import os
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication

from core.fb2.cleaner import scan_fb2_for_spam
from core.fb2.cleaner_rules import (
    export_user_cleaner_rules,
    import_user_cleaner_rules,
    load_cleaner_rules,
    load_raw_user_rules,
    save_user_cleaner_rules,
    test_cleaner_rule_pattern,
)
from core.i18n import LOCALE, init_locale
from core.watch_folder import normalize_watch_rule, prepare_watch_book_item
from ui.controllers.tray_controller import TrayWatchController
from ui.dialogs import BookInspectorDialog, CleanerRulesDialog, WatchFolderRuleDialog

_LOCALES_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "locales")


def _make_fb2_bytes(body_inner_xml):
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">'
        "<description><title-info>"
        "<author><first-name>Иван</first-name><last-name>Тестов</last-name></author>"
        "<book-title>Тестовая книга</book-title>"
        "<lang>ru</lang>"
        "</title-info></description>"
        f"<body>{body_inner_xml}</body>"
        "</FictionBook>"
    ).encode()


class TestUserCleanerRulesPersistence(unittest.TestCase):
    def test_save_override_and_custom_rule_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            user_fp = os.path.join(tmp, "cleaner_rules", "user_rules.json")
            builtin = load_cleaner_rules(user_rules_path=None)
            self.assertGreater(len(builtin), 0)
            first_id = builtin[0].id
            default_enabled = builtin[0].enabled

            entries = [
                {"id": first_id, "enabled": not default_enabled, "confidence": "medium"},
                {
                    "id": "custom_promo_site",
                    "name_ru": "Промо своего сайта",
                    "name_en": "Custom site promo",
                    "scope": "paragraph",
                    "position": "any",
                    "confidence": "high",
                    "enabled": True,
                    "pattern": r"(?i)скачано\s+с\s+superbooks\.test",
                },
            ]
            save_user_cleaner_rules(user_fp, entries, builtin_ids={r.id for r in builtin})
            self.assertTrue(os.path.isfile(user_fp))

            raw = load_raw_user_rules(user_fp)
            self.assertEqual(len(raw), 2)

            merged = load_cleaner_rules(user_rules_path=user_fp)
            by_id = {r.id: r for r in merged}
            self.assertEqual(by_id[first_id].enabled, not default_enabled)
            self.assertEqual(by_id[first_id].confidence, "medium")
            self.assertIn("custom_promo_site", by_id)
            self.assertFalse(by_id["custom_promo_site"].is_builtin)

            xml_bytes = _make_fb2_bytes(
                "<section><title><p>Глава 1</p></title>"
                "<p>Обычный текст главы.</p>"
                "<p>Скачано с superbooks.test бесплатно!</p></section>"
            )
            matches = scan_fb2_for_spam(xml_bytes, rules=merged)
            self.assertTrue(any(m.rule_id == "custom_promo_site" for m in matches))

    def test_redos_pattern_rejected_on_save_and_tester(self):
        with tempfile.TemporaryDirectory() as tmp:
            user_fp = os.path.join(tmp, "user_rules.json")
            with self.assertRaises(ValueError):
                save_user_cleaner_rules(
                    user_fp,
                    [{"id": "bad_redos", "pattern": "(a+)+$", "scope": "paragraph"}],
                )

        res_bad = test_cleaner_rule_pattern("(a+)+$", "aaaaaaa")
        self.assertFalse(res_bad["valid"])
        self.assertTrue(res_bad["error"])

        res_ok = test_cleaner_rule_pattern(r"(?i)promo\s+block", "Here is a Promo Block inside.")
        self.assertTrue(res_ok["valid"])
        self.assertTrue(res_ok["matched"])
        self.assertEqual(res_ok["matches"][0].lower(), "promo block")

        res_start_miss = test_cleaner_rule_pattern(
            r"(?i)подписывайтесь",
            "Подписывайтесь на канал!",
            start_pattern=r"(?i)от автора",
        )
        self.assertTrue(res_start_miss["valid"])
        self.assertFalse(res_start_miss["matched"])

    def test_export_and_import_skips_unsafe_rules(self):
        with tempfile.TemporaryDirectory() as tmp:
            user_fp = os.path.join(tmp, "user_rules.json")
            export_fp = os.path.join(tmp, "exported.json")
            import_src = os.path.join(tmp, "incoming.json")

            save_user_cleaner_rules(
                user_fp,
                [{"id": "custom_one", "name_ru": "Правило 1", "pattern": r"(?i)реклама_1"}],
            )
            export_user_cleaner_rules(user_fp, export_fp)
            self.assertTrue(os.path.isfile(export_fp))

            with open(import_src, "w", encoding="utf-8") as fh:
                json.dump(
                    {
                        "schema_version": 1,
                        "rules": [
                            {"id": "custom_two", "name_ru": "Правило 2", "pattern": r"(?i)реклама_2"},
                            {"id": "unsafe_rule", "name_ru": "Опасное", "pattern": r"(x+)+$"},
                            {"id": "unknown_override_no_pattern", "enabled": False},
                        ],
                    },
                    fh,
                    ensure_ascii=False,
                )

            imported, skipped = import_user_cleaner_rules(import_src, user_fp)
            self.assertEqual(imported, 1)
            self.assertEqual(skipped, 2)
            raw_ids = {r["id"] for r in load_raw_user_rules(user_fp)}
            self.assertEqual(raw_ids, {"custom_one", "custom_two"})


class TestWatchFolderAutoCleanAndTypography(unittest.TestCase):
    def test_normalize_watch_rule_defaults_and_validation(self):
        rule = normalize_watch_rule({"folder": "/tmp/books"})
        self.assertEqual(rule["auto_clean_mode"], "off")
        self.assertFalse(rule["auto_typography_enabled"])
        self.assertTrue(rule["auto_typography_ocr"])
        self.assertTrue(rule["auto_typography_dialogues"])
        self.assertTrue(rule["auto_typography_punct"])
        self.assertFalse(rule["auto_typography_yoficate"])

        bad = normalize_watch_rule({"folder": "/tmp/books", "auto_clean_mode": "invalid_mode"})
        self.assertEqual(bad["auto_clean_mode"], "off")

    def test_prepare_watch_book_item_auto_clean_and_typography(self):
        with tempfile.TemporaryDirectory() as tmp:
            rules_dir = os.path.join(tmp, "cleaner_rules")
            user_fp = os.path.join(rules_dir, "user_rules.json")
            save_user_cleaner_rules(
                user_fp,
                [
                    {
                        "id": "custom_watch_spam",
                        "name_ru": "Тест-спам",
                        "scope": "paragraph",
                        "position": "any",
                        "confidence": "high",
                        "enabled": True,
                        "pattern": r"(?i)удали_этот_спам",
                    }
                ],
            )
            xml_bytes = _make_fb2_bytes(
                "<section><title><p>Глава 1</p></title>"
                "<p>Удали_этот_спам прямо сейчас</p>"
                "<p>- Привет , мир ...</p>"
                "<p>Начало предложения без</p>"
                "<p>продолжения на новой строке.</p></section>"
            )
            item_data = {"display_name": "book.fb2", "meta": {"title": "Тест"}, "cover_bytes": b"jpg"}
            rule = {
                "folder": tmp,
                "auto_clean_mode": "high",
                "auto_typography_enabled": True,
                "auto_typography_ocr": True,
                "auto_typography_dialogues": True,
                "auto_typography_punct": True,
                "auto_typography_yoficate": False,
            }
            stats = prepare_watch_book_item(item_data, xml_bytes, rule, base_dir=tmp)
            self.assertTrue(stats["cleaned"])
            self.assertGreaterEqual(stats["cleaned_removed"], 1)
            self.assertTrue(stats["typography_applied"])
            self.assertGreaterEqual(stats["typography_changes"], 1)

            result_txt = item_data["xml"].decode("utf-8")
            self.assertNotIn("Удали_этот_спам", result_txt)
            self.assertIn("—\u00a0Привет, мир…", result_txt)
            self.assertIn("Начало предложения без продолжения на новой строке.", result_txt)

    def test_tray_notification_prep_suffix_includes_clean_and_typography(self):
        init_locale(_LOCALES_DIR, _LOCALES_DIR)
        LOCALE.set_language("ru")
        suffix = TrayWatchController._format_watch_prep_suffix({
            "repaired_count": 1,
            "cleaned_count": 2,
            "typography_count": 3,
            "enriched_count": 0,
            "covers_generated_count": 0,
        })
        self.assertIn("1", suffix)
        self.assertIn("2", suffix)
        self.assertIn("3", suffix)


class TestStage4DialogsOffscreen(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication([])
        init_locale(_LOCALES_DIR, _LOCALES_DIR)
        LOCALE.set_language("ru")

    def test_cleaner_rules_dialog_add_test_save(self):
        with tempfile.TemporaryDirectory() as tmp:
            user_fp = os.path.join(tmp, "user_rules.json")
            dlg = CleanerRulesDialog(None, user_rules_path=user_fp)
            try:
                initial_count = dlg.rules_list.count()
                self.assertGreater(initial_count, 0)

                dlg._on_add_rule()
                self.assertEqual(dlg.rules_list.count(), initial_count + 1)
                dlg.edit_name.setText("Моё правило")
                dlg.edit_name.textEdited.emit("Моё правило")
                dlg.edit_pattern.setText(r"(?i)секретный_маркер")
                dlg.edit_pattern.textEdited.emit(r"(?i)секретный_маркер")
                dlg.test_input.setPlainText("Здесь есть СЕКРЕТНЫЙ_МАРКЕР в тексте.")
                self.assertIn("1", dlg.lbl_test_status.text())

                dlg._on_save()
                self.assertTrue(dlg.rules_saved)
            finally:
                dlg.deleteLater()

            raw = load_raw_user_rules(user_fp)
            self.assertTrue(any(r.get("name_ru") == "Моё правило" for r in raw))

    def test_inspector_shows_rules_button_when_user_rules_path_set(self):
        with tempfile.TemporaryDirectory() as tmp:
            user_fp = os.path.join(tmp, "user_rules.json")
            dlg = BookInspectorDialog(
                None,
                "sample.fb2",
                {"warnings": [], "toc": [], "images": []},
                user_rules_path=user_fp,
            )
            try:
                self.assertFalse(dlg.btn_cleaner_rules.isHidden())
            finally:
                dlg.deleteLater()

    def test_watch_folder_dialog_persists_clean_and_typography(self):
        with tempfile.TemporaryDirectory() as tmp:
            rule = normalize_watch_rule({
                "folder": tmp,
                "name": "Kindle",
                "auto_clean_mode": "high",
                "auto_typography_enabled": True,
                "auto_typography_ocr": True,
                "auto_typography_dialogues": False,
                "auto_typography_punct": True,
                "auto_typography_yoficate": True,
            })
            dlg = WatchFolderRuleDialog(None, rule=rule)
            try:
                out = dlg.get_rule()
                self.assertEqual(out["auto_clean_mode"], "high")
                self.assertTrue(out["auto_typography_enabled"])
                self.assertTrue(out["auto_typography_ocr"])
                self.assertFalse(out["auto_typography_dialogues"])
                self.assertTrue(out["auto_typography_punct"])
                self.assertTrue(out["auto_typography_yoficate"])
            finally:
                dlg.deleteLater()


if __name__ == "__main__":
    unittest.main()
