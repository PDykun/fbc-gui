"""Тесты мастера первого запуска и режимов интерфейса (Базовый / Студия)."""

import json
import os
import tempfile
import unittest
from unittest.mock import patch

from PyQt6.QtCore import QEvent, QObject, pyqtSignal
from PyQt6.QtWidgets import QApplication

import fbc_gui
from core.config import (
    UI_MODE_BASIC,
    UI_MODE_STUDIO,
    get_default_app_settings,
    is_basic_ui_mode,
    load_app_settings,
    normalize_ui_mode,
)
from core.i18n import tr
from core.migrations import run_startup_migrations
from core.reader_monitor import ReaderConnectionInfo
from ui.dialogs import CoverStudioDialog, FirstRunWizardDialog


def _write_json(path: str, data: dict) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)


def _read_json(path: str) -> dict:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


class _FakeEnsureWorker(QObject):
    status_changed = pyqtSignal(str)
    progress_changed = pyqtSignal(int, int, str)
    finished_check = pyqtSignal(dict)
    finished = pyqtSignal()

    def __init__(self, result: dict):
        super().__init__()
        self._result = dict(result)
        self._running = False
        self.started_count = 0

    def isRunning(self) -> bool:
        return self._running

    def start(self) -> None:
        self.started_count += 1
        self.status_changed.emit("downloading:not_found")
        self.progress_changed.emit(512 * 1024, 1024 * 1024, "fb2cng.zip")
        self.finished_check.emit(dict(self._result))
        self.finished.emit()

    def requestInterruption(self) -> None:
        self._running = False

    def quit(self) -> None:
        self._running = False

    def wait(self, _ms: int = 0) -> bool:
        return True


class TestUiModeConfigAndMigration(unittest.TestCase):
    def test_normalize_and_is_basic_ui_mode(self):
        self.assertEqual(normalize_ui_mode("basic"), UI_MODE_BASIC)
        self.assertEqual(normalize_ui_mode(" BASIC "), UI_MODE_BASIC)
        self.assertEqual(normalize_ui_mode("studio"), UI_MODE_STUDIO)
        self.assertEqual(normalize_ui_mode("unknown"), UI_MODE_STUDIO)
        self.assertEqual(normalize_ui_mode(None), UI_MODE_STUDIO)

        self.assertTrue(is_basic_ui_mode({"ui_mode": "basic"}))
        self.assertFalse(is_basic_ui_mode({"ui_mode": "studio"}))
        self.assertFalse(is_basic_ui_mode({}))

    def test_load_app_settings_normalizes_ui_mode_and_onboarding(self):
        defaults = get_default_app_settings()
        self.assertEqual(defaults["ui_mode"], UI_MODE_STUDIO)
        self.assertEqual(defaults["onboarding_completed"], "false")

        with tempfile.TemporaryDirectory() as td:
            sp = os.path.join(td, "settings.json")
            _write_json(sp, {"ui_mode": "INVALID", "onboarding_completed": "not_a_bool"})
            loaded = get_default_app_settings()
            load_app_settings(sp, loaded)
            self.assertEqual(loaded["ui_mode"], UI_MODE_STUDIO)
            self.assertEqual(loaded["onboarding_completed"], "false")

            _write_json(sp, {"ui_mode": "basic", "onboarding_completed": "true"})
            loaded2 = get_default_app_settings()
            load_app_settings(sp, loaded2)
            self.assertEqual(loaded2["ui_mode"], UI_MODE_BASIC)
            self.assertEqual(loaded2["onboarding_completed"], "true")

    def test_migration_448_marks_existing_user_completed_silently(self):
        with tempfile.TemporaryDirectory() as td:
            bundled = os.path.join(td, "presets_defaults")
            presets = os.path.join(td, "presets")
            os.makedirs(bundled, exist_ok=True)
            os.makedirs(presets, exist_ok=True)

            settings_fp = os.path.join(td, "settings.json")
            _write_json(settings_fp, {"theme": "Modern", "output_format": "kfx"})

            report = run_startup_migrations(
                td,
                bundled,
                presets,
                settings_path=settings_fp,
                current_build=448,
            )
            self.assertIn("448_existing_user_skip_onboarding", report.applied_migrations)
            self.assertFalse(report.has_user_visible_changes())

            after = _read_json(settings_fp)
            self.assertEqual(after["onboarding_completed"], "true")
            self.assertEqual(after["ui_mode"], UI_MODE_STUDIO)

    def test_migration_448_leaves_fresh_install_ready_for_wizard(self):
        with tempfile.TemporaryDirectory() as td:
            bundled = os.path.join(td, "presets_defaults")
            presets = os.path.join(td, "presets")
            os.makedirs(bundled, exist_ok=True)
            os.makedirs(presets, exist_ok=True)

            settings_fp = os.path.join(td, "settings.json")
            report = run_startup_migrations(
                td,
                bundled,
                presets,
                settings_path=settings_fp,
                current_build=448,
            )
            self.assertFalse(os.path.exists(settings_fp))
            self.assertFalse(report.has_user_visible_changes())
            loaded = get_default_app_settings()
            load_app_settings(settings_fp, loaded)
            self.assertEqual(loaded["onboarding_completed"], "false")


class TestUiModeAndWizardGui(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication([])

    def tearDown(self):
        self._app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self._app.processEvents()

    def _create_main_window(self):
        with (
            patch.object(fbc_gui.MainWindow, "init_tray_and_watch"),
            patch.object(fbc_gui.MainWindow, "init_reader_monitor"),
            patch.object(fbc_gui.MainWindow, "_ensure_fbc_on_startup"),
            patch.object(fbc_gui.MainWindow, "_schedule_startup_update_check"),
            patch.object(fbc_gui.MainWindow, "save_app_settings"),
            patch.object(fbc_gui.MainWindow, "update_fbc_config_file"),
        ):
            return fbc_gui.MainWindow()

    def test_switch_studio_to_basic_and_back_hides_and_restores_controls(self):
        td = tempfile.TemporaryDirectory()
        win = self._create_main_window()
        win.css_path = os.path.join(td.name, "ebook_styles.css")
        try:
            win.show()
            self._app.processEvents()

            # Настраиваем тестовые данные: пользовательский CSS + 1 книга в очереди
            win.custom_css_edit.setPlainText("p.custom { color: #333; }")
            win.files_data = {
                "1": {
                    "path": "/tmp/sample.fb2",
                    "display_name": "sample.fb2",
                    "source_key": "/tmp/sample.fb2",
                    "meta": {"last": "Толстой", "first": "Лев", "mid": "", "series": "", "num": "", "title": "Война"},
                }
            }
            win._repopulate_table_from_files_data("1")
            self._app.processEvents()

            # Режим «Студия»
            win.apply_ui_mode(UI_MODE_STUDIO, save=False)
            self._app.processEvents()
            self.assertFalse(win.btn_lan_server.isHidden())
            self.assertFalse(win.css_code_card.isHidden())
            self.assertFalse(win.btn_sel_ai.isHidden())
            self.assertFalse(win.settings_cat_buttons["ai"].isHidden())
            self.assertTrue(win._act_ui_mode_studio.isChecked())

            studio_spec = win._build_table_context_menu_spec([0], 0, "1")
            studio_labels = [item.label for item in studio_spec if not item.separator]
            self.assertIn(tr("converter.ctx_xray_wordwise"), studio_labels)
            self.assertIn(tr("converter.ctx_export_audiobook"), studio_labels)
            self.assertIn(tr("converter.ctx_debug_convert"), studio_labels)

            # Переключаемся в категорию AI, затем переходим в «Базовый» режим
            win.select_settings_category("ai")
            win.app_settings["watch_folders"] = [{"folder": "/tmp/in", "enabled": True}]
            with patch.object(win, "show_toast") as mock_toast:
                win.apply_ui_mode(UI_MODE_BASIC, save=False, notify_watch=True)
            self._app.processEvents()

            # Тост об активных папках наблюдения показан, но правила не отключены
            mock_toast.assert_called_once()
            self.assertTrue(win.app_settings["watch_folders"][0]["enabled"])

            # Скрытые элементы в Базовом режиме
            self.assertTrue(win.btn_lan_server.isHidden())
            self.assertTrue(win.css_code_card.isHidden())
            self.assertTrue(win.btn_sel_ai.isHidden())
            self.assertTrue(win.settings_cat_buttons["ai"].isHidden())
            self.assertEqual(win._settings_active_category, "general")
            self.assertTrue(win._act_ui_mode_basic.isChecked())

            # Контекстное меню не содержит AI/TTS и отладку
            basic_spec = win._build_table_context_menu_spec([0], 0, "1")
            basic_labels = [item.label for item in basic_spec if not item.separator]
            self.assertNotIn(tr("converter.ctx_xray_wordwise"), basic_labels)
            self.assertNotIn(tr("converter.ctx_export_audiobook"), basic_labels)
            self.assertNotIn(tr("converter.ctx_debug_convert"), basic_labels)
            self.assertIn(tr("converter.ctx_inspect"), basic_labels)

            # Карточки Watch Folders и LAN-сервера скрыты в своих категориях
            win.select_settings_category("automation")
            studio_auto_cards = [
                c["card"] for c in win._settings_cards if c["category"] == "automation" and c.get("studio_only")
            ]
            self.assertTrue(studio_auto_cards)
            self.assertTrue(all(card.isHidden() for card in studio_auto_cards))

            win.select_settings_category("delivery")
            studio_deliv_cards = [
                c["card"] for c in win._settings_cards if c["category"] == "delivery" and c.get("studio_only")
            ]
            self.assertTrue(studio_deliv_cards)
            self.assertTrue(all(card.isHidden() for card in studio_deliv_cards))

            # Живой поиск по скрытым настройкам показывает подсказку про режим «Студия»
            win.settings_search_edit.setText("Ollama")
            self._app.processEvents()
            self.assertFalse(win.lbl_settings_search_empty.isHidden())
            self.assertEqual(win.lbl_settings_search_empty.text(), tr("settings.search_hidden_in_basic"))
            win.settings_search_edit.clear()

            # Пользовательский CSS не потерян
            self.assertEqual(win.custom_css_edit.toPlainText(), "p.custom { color: #333; }")

            # Возврат в «Студию» восстанавливает все элементы
            win.apply_ui_mode(UI_MODE_STUDIO, save=False)
            self._app.processEvents()
            self.assertFalse(win.btn_lan_server.isHidden())
            self.assertFalse(win.css_code_card.isHidden())
            self.assertFalse(win.btn_sel_ai.isHidden())
            self.assertFalse(win.settings_cat_buttons["ai"].isHidden())
            self.assertTrue(win._act_ui_mode_studio.isChecked())
        finally:
            win._force_quit = True
            win.close()
            win.deleteLater()
            self._app.processEvents()
            td.cleanup()

    def test_cover_studio_hides_ai_background_card_in_basic_mode(self):
        win = self._create_main_window()
        try:
            book_data = {"meta": {"title": "Дюна", "last": "Герберт", "first": "Фрэнк"}}

            win.apply_ui_mode(UI_MODE_BASIC, save=False)
            dlg_basic = CoverStudioDialog(win, book_data=book_data, books_count=1)
            try:
                for w in list(dlg_basic._preview_workers):
                    w.wait(5000)
                if dlg_basic._thumb_worker is not None:
                    dlg_basic._thumb_worker.wait(5000)
                self.assertFalse(hasattr(dlg_basic, "btn_ai_generate"))
            finally:
                dlg_basic.close()
                dlg_basic.deleteLater()
                self._app.processEvents()

            win.apply_ui_mode(UI_MODE_STUDIO, save=False)
            dlg_studio = CoverStudioDialog(win, book_data=book_data, books_count=1)
            try:
                for w in list(dlg_studio._preview_workers):
                    w.wait(5000)
                if dlg_studio._thumb_worker is not None:
                    dlg_studio._thumb_worker.wait(5000)
                self.assertTrue(hasattr(dlg_studio, "btn_ai_generate"))
            finally:
                dlg_studio.close()
                dlg_studio.deleteLater()
                self._app.processEvents()
        finally:
            win._force_quit = True
            win.close()
            win.deleteLater()
            self._app.processEvents()

    def test_first_run_wizard_3_step_flow_and_defaults(self):
        with tempfile.TemporaryDirectory() as td:
            presets_dir = os.path.join(td, "presets")
            fake_fbc = os.path.join(td, "fb2cng")
            with open(fake_fbc, "wb") as fh:
                fh.write(b"#!/bin/sh\n")

            _write_json(
                os.path.join(presets_dir, "Kobo_KEPUB3.fbcpreset.json"),
                {
                    "schema_version": 1,
                    "name": "Kobo (KEPUB3)",
                    "settings": {"device_profile": "kobo", "output_format": "kepub3", "device_sync_mode": "usb"},
                    "css_content": "",
                },
            )
            _write_json(
                os.path.join(presets_dir, "Kindle_Paperwhite.fbcpreset.json"),
                {
                    "schema_version": 1,
                    "name": "Kindle Paperwhite",
                    "settings": {"device_profile": "kindle", "output_format": "kfx", "device_sync_mode": "usb"},
                    "css_content": "",
                },
            )

            detected_kobo = ReaderConnectionInfo(
                kind="folder",
                name="Kobo Clara Colour",
                path="/Volumes/KOBOeReader",
                device_id="kobo-1",
            )

            dlg = FirstRunWizardDialog(
                None,
                base_dir=td,
                presets_dir=presets_dir,
                app_settings={"ui_mode": UI_MODE_STUDIO},
                connected_readers=[detected_kobo],
                is_first_run=True,
                initial_fbc_cmd=fake_fbc,
                initial_fbc_version="v2.1.0",
            )
            try:
                # Шаг 1: автоопределение Kobo, комбобокс моделей Kindle скрыт
                self.assertEqual(dlg._selected_family, "kobo")
                self.assertEqual(dlg._selected_profile, "kobo")
                self.assertTrue(dlg.kindle_model_wrap.isHidden())

                # Переключение на Kindle показывает выбор модели
                dlg._select_family("kindle")
                self.assertFalse(dlg.kindle_model_wrap.isHidden())
                dlg._select_family("kobo")
                self.assertTrue(dlg.kindle_model_wrap.isHidden())

                # Шаг 2: пресет Kobo выбран, режим интерфейса по умолчанию — Базовый
                dlg._go_to_step(1)
                self.assertEqual(dlg._selected_ui_mode, UI_MODE_BASIC)
                self.assertEqual(dlg.preset_combo.currentData(), "Kobo (KEPUB3)")
                self.assertIn("KEPUB3", dlg.lbl_preset_summary.text())

                # Шаг 3: fb2cng уже найден -> сразу готов к завершению
                dlg._go_to_step(2)
                self.assertTrue(dlg.btn_finish.isEnabled())
                res = dlg.get_result()
                self.assertEqual(res["device_profile"], "kobo")
                self.assertEqual(res["preset_name"], "Kobo (KEPUB3)")
                self.assertEqual(res["ui_mode"], UI_MODE_BASIC)
                self.assertEqual(res["fbc_cmd"], fake_fbc)
            finally:
                dlg.close()
                dlg.deleteLater()
                self._app.processEvents()

    def test_first_run_wizard_step3_worker_success_error_and_skip(self):
        # 1. Успешная автоустановка fb2cng через worker_factory
        ok_worker = _FakeEnsureWorker({"ok": True, "path": "/tmp/fb2cng", "version": "v2.5.0"})
        dlg = FirstRunWizardDialog(
            None,
            app_settings={"ui_mode": UI_MODE_STUDIO},
            is_first_run=False,
            worker_factory=lambda _bd, _ver, _parent: ok_worker,
        )
        try:
            # При повторном запуске сохраняется текущий режим (Студия)
            self.assertEqual(dlg._selected_ui_mode, UI_MODE_STUDIO)
            dlg._go_to_step(2)
            self._app.processEvents()
            self.assertEqual(ok_worker.started_count, 1)
            self.assertTrue(dlg._fbc_ready)
            self.assertEqual(dlg.get_result()["fbc_cmd"], "/tmp/fb2cng")
            self.assertTrue(dlg.btn_finish.isEnabled())
        finally:
            dlg.close()
            dlg.deleteLater()
            self._app.processEvents()

        # 2. Ошибка сети -> кнопки «Повторить» и «Пропустить пока»
        err_worker = _FakeEnsureWorker({"ok": False, "error": "Connection refused"})
        dlg_err = FirstRunWizardDialog(
            None,
            is_first_run=True,
            worker_factory=lambda _bd, _ver, _parent: err_worker,
        )
        try:
            dlg_err._go_to_step(2)
            self._app.processEvents()
            self.assertFalse(dlg_err._fbc_ready)
            self.assertFalse(dlg_err.btn_fbc_retry.isHidden())
            self.assertFalse(dlg_err.btn_fbc_skip.isHidden())

            dlg_err._on_skip_fbc_clicked()
            self.assertTrue(dlg_err._fbc_skipped)
            self.assertTrue(dlg_err.btn_finish.isEnabled())
            self.assertEqual(dlg_err.get_result()["fbc_cmd"], "")
        finally:
            dlg_err.close()
            dlg_err.deleteLater()
            self._app.processEvents()

    def test_startup_triggers_or_defers_first_run_wizard(self):
        win = self._create_main_window()
        try:
            win.app_settings["onboarding_completed"] = "false"

            # Когда окно скрыто (--minimized), мастер откладывается
            win.hide()
            with patch.object(win, "open_first_run_wizard") as mock_open:
                win._ensure_fbc_on_startup()
                mock_open.assert_not_called()
                self.assertTrue(win._pending_first_run_wizard)

            # Когда окно видимо, мастер запускается сразу
            win._pending_first_run_wizard = False
            win.show()
            self._app.processEvents()
            with patch.object(win, "open_first_run_wizard") as mock_open:
                win._ensure_fbc_on_startup()
                mock_open.assert_called_once_with(is_first_run=True)
        finally:
            win._force_quit = True
            win.close()
            win.deleteLater()
            self._app.processEvents()


if __name__ == "__main__":
    unittest.main()
