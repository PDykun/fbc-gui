"""Offscreen-тесты адаптеров и миксинов SettingsController."""

from __future__ import annotations

import os
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication, QComboBox, QLabel, QLineEdit, QPushButton, QWidget

from core.ai import DEFAULT_LLM_URLS, DEFAULT_TTS_MODELS, DEFAULT_TTS_URLS, AiCache
from core.i18n import LOCALE, init_locale
from ui.controllers import ai_settings_controller as ai_sc_mod
from ui.controllers import delivery_settings_controller as deliv_sc_mod
from ui.controllers.ai_settings_controller import AiSettingsControllerMixin
from ui.controllers.delivery_settings_controller import DeliverySettingsControllerMixin

_LOCALES_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "locales")
init_locale(_LOCALES_DIR, _LOCALES_DIR)
LOCALE.set_language("ru")
_APP = QApplication.instance() or QApplication([])


class _FakeSignal:
    def __init__(self) -> None:
        self._callbacks: list = []

    def connect(self, cb) -> None:
        self._callbacks.append(cb)

    def emit(self, *args) -> None:
        for cb in list(self._callbacks):
            cb(*args)


class _SyncBgWorker:
    """Синхронный тестовый двойник BackgroundTaskWorker для детерминированных offscreen-тестов."""

    instances: list[_SyncBgWorker] = []

    def __init__(self, fn, parent=None) -> None:
        self._fn = fn
        self.parent = parent
        self._running = False
        self.deleted = False
        self.finished_task = _FakeSignal()
        self.finished = _FakeSignal()
        _SyncBgWorker.instances.append(self)

    def isRunning(self) -> bool:
        return self._running

    def deleteLater(self) -> None:
        self.deleted = True

    def start(self) -> None:
        self._running = True
        try:
            res = self._fn()
            err = None
        except Exception as exc:
            res = None
            err = exc
        finally:
            self._running = False
        self.finished_task.emit(res, err)
        self.finished.emit()


class _FakeAiSettingsHost(QWidget, AiSettingsControllerMixin):
    def __init__(self, base_dir: str) -> None:
        super().__init__()
        self.base_dir = base_dir
        self.app_settings: dict[str, object] = {
            "ai_enabled": "true",
            "ai_llm_enabled": "true",
            "ai_llm_provider": "ollama",
            "ai_llm_base_url": "",
            "ai_llm_model": "",
            "ai_tts_enabled": "true",
            "ai_tts_engine": "kokoro",
            "ai_tts_base_url": "",
            "ai_tts_model": "",
            "ai_tts_voice": "",
        }
        self._closing = False
        self.saved_count = 0
        self.scheduled_save_count = 0
        self.visibility_refreshed = 0

        self.ai_llm_url_edit = QLineEdit(self)
        self.ai_image_url_edit = QLineEdit(self)
        self.ai_tts_url_edit = QLineEdit(self)
        self.ai_tts_model_edit = QLineEdit(self)
        self.ai_tts_voice_edit = QLineEdit(self)
        self.ai_llm_model_edit = QLineEdit(self)

        self.lbl_ai_cache_stats = QLabel(self)
        self.lbl_ai_llm_status = QLabel(self)
        self.lbl_ai_image_status = QLabel(self)
        self.lbl_ai_tts_status = QLabel(self)

        self.btn_ai_test_llm = QPushButton("Test", self)
        self.btn_ai_tts_fetch_voices = QPushButton("Voices", self)
        self.btn_ai_llm_fetch_models = QPushButton("Models", self)
        self.btn_ai_llm_pull_model = QPushButton("Pull", self)
        self.btn_ai_tts_fetch_models = QPushButton("TTS Models", self)
        self.btn_ai_tts_pull_model = QPushButton("TTS Pull", self)

    def save_app_settings(self) -> None:
        self.saved_count += 1

    def _schedule_settings_save(self, update_fbc_config: bool = False) -> None:
        self.scheduled_save_count += 1

    def refresh_settings_visibility(self) -> None:
        self.visibility_refreshed += 1


class TestAiSettingsControllerMixin(unittest.TestCase):
    def setUp(self) -> None:
        _SyncBgWorker.instances.clear()

    def test_on_ai_setting_changed_updates_widgets_and_ollama_visibility(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            host = _FakeAiSettingsHost(tmp)
            try:
                # Смена LLM-провайдера на openai: подставляет URL и скрывает кнопки Ollama LLM
                host.on_ai_setting_changed("ai_llm_provider", "openai")
                self.assertEqual(host.app_settings["ai_llm_base_url"], DEFAULT_LLM_URLS["openai"])
                self.assertEqual(host.ai_llm_url_edit.text(), DEFAULT_LLM_URLS["openai"])
                self.assertEqual(host.saved_count, 1)
                self.assertEqual(host.visibility_refreshed, 1)
                self.assertTrue(host.btn_ai_llm_fetch_models.isHidden())
                self.assertTrue(host.btn_ai_llm_pull_model.isHidden())

                # Смена TTS-движка на ollama_tts: подставляет URL, плейсхолдер модели и показывает кнопки Ollama TTS
                host.on_ai_setting_changed("ai_tts_engine", "ollama_tts")
                self.assertEqual(host.app_settings["ai_tts_base_url"], DEFAULT_TTS_URLS["ollama_tts"])
                self.assertEqual(host.ai_tts_url_edit.text(), DEFAULT_TTS_URLS["ollama_tts"])
                self.assertEqual(host.ai_tts_model_edit.placeholderText(), DEFAULT_TTS_MODELS["ollama_tts"])
                self.assertFalse(host.btn_ai_tts_fetch_models.isHidden())
                self.assertFalse(host.btn_ai_tts_pull_model.isHidden())

                # Текстовое поле сохраняется с debounce
                host.on_ai_setting_changed("ai_llm_model", " gpt-4o-mini ")
                self.assertEqual(host.app_settings["ai_llm_model"], "gpt-4o-mini")
                self.assertEqual(host.scheduled_save_count, 1)
            finally:
                host.deleteLater()

    def test_bg_connection_test_and_closing_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            host = _FakeAiSettingsHost(tmp)
            try:
                with (
                    patch.object(ai_sc_mod, "BackgroundTaskWorker", _SyncBgWorker),
                    patch.object(ai_sc_mod, "show_themed_message") as mock_msg,
                ):
                    host._run_ai_connection_test(lambda _cfg: (True, "OK 200"), "btn_ai_test_llm")
                    self.assertTrue(host.btn_ai_test_llm.isEnabled())
                    self.assertIsNone(getattr(host, "_ai_test_worker", None))
                    self.assertTrue(_SyncBgWorker.instances[-1].deleted)
                    mock_msg.assert_called_once()
                    self.assertEqual(mock_msg.call_args[0][3], "info")

                    # При _closing=True диалог не показывается
                    mock_msg.reset_mock()
                    host._closing = True
                    host._run_ai_connection_test(lambda _cfg: (True, "late"), "btn_ai_test_llm")
                    mock_msg.assert_not_called()
            finally:
                host.deleteLater()

    def test_fetch_tts_voices_and_ollama_models_update_settings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            host = _FakeAiSettingsHost(tmp)
            try:
                with (
                    patch.object(ai_sc_mod, "BackgroundTaskWorker", _SyncBgWorker),
                    patch("core.ai.fetch_tts_voices", return_value=(["af_heart", "ru_x"], "ok")),
                    patch.object(ai_sc_mod.QInputDialog, "getItem", return_value=("ru_x", True)),
                ):
                    host.fetch_ai_tts_voices_clicked()
                    self.assertEqual(host.app_settings["ai_tts_voice"], "ru_x")
                    self.assertEqual(host.ai_tts_voice_edit.text(), "ru_x")
                    self.assertTrue(host.btn_ai_tts_fetch_voices.isEnabled())

                with (
                    patch.object(ai_sc_mod, "BackgroundTaskWorker", _SyncBgWorker),
                    patch("core.ai.fetch_ollama_models", return_value=(["llama3.2", "qwen2.5"], "ok")),
                    patch.object(ai_sc_mod.QInputDialog, "getItem", return_value=("qwen2.5", True)),
                ):
                    host.fetch_ai_llm_ollama_models_clicked()
                    self.assertEqual(host.app_settings["ai_llm_model"], "qwen2.5")
                    self.assertEqual(host.ai_llm_model_edit.text(), "qwen2.5")
                    self.assertTrue(host.btn_ai_llm_fetch_models.isEnabled())
            finally:
                host.deleteLater()

    def test_ai_cache_stats_and_clear(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            host = _FakeAiSettingsHost(tmp)
            try:
                cache_path = host._get_ai_cache_path()
                with AiCache(cache_path) as cache:
                    cache.set("k1", "text", b"hello world")
                host.refresh_ai_cache_stats_label()
                self.assertIn("1", host.lbl_ai_cache_stats.text())

                with patch.object(ai_sc_mod, "show_themed_message") as mock_msg:
                    host.clear_ai_cache_clicked()
                    mock_msg.assert_called_once()
                self.assertIn("0", host.lbl_ai_cache_stats.text())
            finally:
                host.deleteLater()


class _FakeTestEmailWorker:
    instances: list[_FakeTestEmailWorker] = []

    def __init__(self, settings, app_name="", app_version="", parent=None) -> None:
        self.settings = settings
        self.app_name = app_name
        self.app_version = app_version
        self.parent = parent
        self._running = False
        self.deleted = False
        self.finished_test = _FakeSignal()
        self.finished = _FakeSignal()
        _FakeTestEmailWorker.instances.append(self)

    def isRunning(self) -> bool:
        return self._running

    def deleteLater(self) -> None:
        self.deleted = True

    def start(self) -> None:
        self._running = True
        self._running = False
        self.finished_test.emit(True, "")
        self.finished.emit()


class _FakeProgressDlg:
    instances: list[_FakeProgressDlg] = []

    def __init__(self, parent, total, **kwargs) -> None:
        self.parent = parent
        self.total = total
        self.kwargs = kwargs
        self.cancel_requested = _FakeSignal()
        self.opened = False
        self.closed = False
        self.deleted = False
        _FakeProgressDlg.instances.append(self)

    def update_secondary(self, *args) -> None:
        pass

    def open(self) -> None:
        self.opened = True

    def finish_and_close(self) -> None:
        self.closed = True

    def deleteLater(self) -> None:
        self.deleted = True


class _FakeDeviceSyncWorker:
    instances: list[_FakeDeviceSyncWorker] = []
    auto_finish_result: tuple[bool, str] | None = (True, "Synced 2 books")

    def __init__(self, **kwargs) -> None:
        self.kwargs = kwargs
        self._running = False
        self.cancelled = False
        self.deleted = False
        self.last_error_code = ""
        self.last_error_path = ""
        self.sync_progress = _FakeSignal()
        self.finished_sync = _FakeSignal()
        self.finished = _FakeSignal()
        _FakeDeviceSyncWorker.instances.append(self)

    def isRunning(self) -> bool:
        return self._running

    def cancel(self) -> None:
        self.cancelled = True

    def deleteLater(self) -> None:
        self.deleted = True

    def start(self) -> None:
        self._running = True
        if self.auto_finish_result is not None:
            ok, output = self.auto_finish_result
            self._running = False
            self.finished_sync.emit(ok, output, bool(self.kwargs.get("dry_run", False)))
            self.finished.emit()


class _FakeDeliverySettingsHost(QWidget, DeliverySettingsControllerMixin):
    def __init__(self) -> None:
        super().__init__()
        self.app_name = "FBC GUI"
        self.app_version = "2.19"
        self._closing = False
        self.files_data: dict[str, dict] = {}
        self.app_settings: dict[str, object] = {
            "output_format": "epub",
            "device_profile": "custom",
            "device_sync_mode": "mtp",
            "device_sync_target": "documents/books",
            "device_sync_delete_after_send": "false",
            "file_name_transliterate": "false",
            "save_mode": "source",
            "custom_output_dir": "",
            "filename_mode": "default",
            "filename_tokens": None,
            "email_auto_send": "false",
            "smtp_host": "",
            "smtp_port": "465",
            "smtp_user": "",
            "smtp_password": "",
            "email_to": "",
            "remarkable_cloud_url": "https://webapp-prod.cloud.remarkable.engineering",
        }
        self.saved_count = 0
        self.scheduled_save_count = 0
        self.visibility_refreshed = 0
        self.format_changes: list[str] = []
        self.conversion_calls: list[tuple[list, dict]] = []
        self.selected_mtp_id = "mtp-dev-42"

        self.btn_convert = QPushButton("Convert", self)
        self.btn_test_email = QPushButton("Test Email", self)
        self.btn_sync_test_conn = QPushButton("Test Sync", self)
        self.btn_sync_now = QPushButton("Sync", self)
        self.btn_sync_dry_run = QPushButton("Dry Run", self)
        self.btn_sync_device = QPushButton("Send", self)
        self.btn_choose_sync_target = QPushButton("Choose", self)
        self.device_sync_mode_combo = QComboBox(self)
        for m in ("mtp", "usb", "folder", "remarkable", "webdav", "sftp", "koreader"):
            self.device_sync_mode_combo.addItem(m, m)
        self.device_sync_target_edit = QLineEdit(self)
        self.remarkable_cloud_token_edit = QLineEdit(self)

    def save_app_settings(self) -> None:
        self.saved_count += 1

    def _schedule_settings_save(self, update_fbc_config: bool = False) -> None:
        self.scheduled_save_count += 1

    def refresh_settings_visibility(self) -> None:
        self.visibility_refreshed += 1

    def on_format_changed(self, fmt_val: str) -> None:
        self.format_changes.append(fmt_val)
        self.app_settings["output_format"] = fmt_val

    def _get_selected_mtp_device_id(self) -> str:
        return self.selected_mtp_id

    def _run_conversion(self, items, debug=False, device_sync_params=None) -> None:
        self.conversion_calls.append((list(items), dict(device_sync_params or {})))


class TestDeliverySettingsControllerMixin(unittest.TestCase):
    def setUp(self) -> None:
        _SyncBgWorker.instances.clear()
        _FakeTestEmailWorker.instances.clear()
        _FakeProgressDlg.instances.clear()
        _FakeDeviceSyncWorker.instances.clear()
        _FakeDeviceSyncWorker.auto_finish_result = (True, "Synced 2 books")

    def test_email_fields_and_test_email_lifecycle(self) -> None:
        host = _FakeDeliverySettingsHost()
        try:
            # Секрет smtp_password не должен обрезаться через strip()
            host.on_email_field_changed("smtp_password", "  pass with spaces  ")
            self.assertEqual(host.app_settings["smtp_password"], "  pass with spaces  ")
            host.on_email_field_changed("smtp_host", "  smtp.example.com ")
            self.assertEqual(host.app_settings["smtp_host"], "smtp.example.com")
            self.assertEqual(host.scheduled_save_count, 2)

            # Неполная конфигурация SMTP → предупреждение без запуска воркера
            with (
                patch.object(deliv_sc_mod, "TestEmailWorker", _FakeTestEmailWorker),
                patch.object(deliv_sc_mod, "show_themed_message") as mock_msg,
            ):
                host.send_test_email_clicked()
                self.assertEqual(len(_FakeTestEmailWorker.instances), 0)
                mock_msg.assert_called_once()
                self.assertEqual(mock_msg.call_args[0][3], "warning")

            # Полная конфигурация SMTP → запуск воркера, восстановление кнопки и deleteLater
            host.app_settings["smtp_user"] = "user@example.com"
            host.app_settings["email_to"] = "kindle@example.com"
            with (
                patch.object(deliv_sc_mod, "TestEmailWorker", _FakeTestEmailWorker),
                patch.object(deliv_sc_mod, "show_themed_message") as mock_msg,
            ):
                host.send_test_email_clicked()
                self.assertEqual(len(_FakeTestEmailWorker.instances), 1)
                self.assertTrue(_FakeTestEmailWorker.instances[0].deleted)
                self.assertTrue(host.btn_test_email.isEnabled())
                self.assertIsNone(getattr(host, "_test_email_worker", None))
                mock_msg.assert_called_once()
                self.assertEqual(mock_msg.call_args[0][3], "info")

                # При _closing=True уведомление не показывается
                mock_msg.reset_mock()
                host._closing = True
                host._on_test_email_finished(True, "")
                mock_msg.assert_not_called()
        finally:
            host.deleteLater()

    def test_sync_mode_kobo_remarkable_network_metadata_opds_settings(self) -> None:
        host = _FakeDeliverySettingsHost()
        try:
            host.on_device_sync_mode_changed("folder")
            self.assertEqual(host.app_settings["device_sync_mode"], "folder")
            self.assertTrue(host.btn_choose_sync_target.isEnabled())

            host.on_device_sync_mode_changed("invalid_mode")
            self.assertEqual(host.app_settings["device_sync_mode"], "mtp")
            self.assertFalse(host.btn_choose_sync_target.isEnabled())

            host.on_kobo_db_field_changed("kobo_db_sync_enabled", "TRUE")
            self.assertEqual(host.app_settings["kobo_db_sync_enabled"], "true")

            host.on_remarkable_field_changed("remarkable_cloud_token", "  tok  ")
            self.assertEqual(host.app_settings["remarkable_cloud_token"], "  tok  ")
            host.on_remarkable_field_changed("remarkable_transport", "cloud")
            self.assertEqual(host.app_settings["remarkable_transport"], "cloud")

            host.on_network_delivery_field_changed("webdav_password", "  pw ")
            self.assertEqual(host.app_settings["webdav_password"], "  pw ")
            host.on_network_delivery_field_changed("webdav_url", " https://dav.local ")
            self.assertEqual(host.app_settings["webdav_url"], "https://dav.local")

            host.on_metadata_provider_toggled("openlibrary", False)
            self.assertNotIn("openlibrary", host.app_settings["metadata_providers"])
            host.on_metadata_provider_toggled("openlibrary", True)
            self.assertIn("openlibrary", host.app_settings["metadata_providers"])

            host.on_opds_field_changed("opds_password", "  opds-pw ")
            self.assertEqual(host.app_settings["opds_password"], "  opds-pw ")
            host.on_opds_field_changed("opds_url", " https://opds.local ")
            self.assertEqual(host.app_settings["opds_url"], "https://opds.local")
        finally:
            host.deleteLater()

    def test_network_connection_test_and_remarkable_pairing(self) -> None:
        host = _FakeDeliverySettingsHost()
        try:
            host.app_settings["device_sync_mode"] = "webdav"
            with (
                patch.object(deliv_sc_mod, "BackgroundTaskWorker", _SyncBgWorker),
                patch("core.network_delivery.test_network_delivery_connection", return_value=(True, "WebDAV OK")),
                patch.object(deliv_sc_mod, "show_themed_message") as mock_msg,
            ):
                host.test_device_sync_connection_clicked()
                self.assertTrue(host.btn_sync_test_conn.isEnabled())
                self.assertIsNone(getattr(host, "_sync_test_worker", None))
                mock_msg.assert_called_once()
                self.assertEqual(mock_msg.call_args[0][3], "info")

            with (
                patch.object(deliv_sc_mod, "BackgroundTaskWorker", _SyncBgWorker),
                patch.object(deliv_sc_mod.QInputDialog, "getText", return_value=("abcd1234", True)),
                patch("core.remarkable_driver.register_remarkable_cloud_device", return_value="jwt-token-xyz"),
                patch.object(deliv_sc_mod, "show_themed_message") as mock_msg,
            ):
                host.pair_remarkable_cloud_clicked()
                self.assertEqual(host.app_settings["remarkable_cloud_token"], "jwt-token-xyz")
                self.assertEqual(host.remarkable_cloud_token_edit.text(), "jwt-token-xyz")
                mock_msg.assert_called_once()
                self.assertEqual(mock_msg.call_args[0][3], "info")
        finally:
            host.deleteLater()

    def test_send_to_reader_format_mismatch_and_target_items_conversion(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fb2_path = os.path.join(tmp, "book.fb2")
            with open(fb2_path, "w", encoding="utf-8") as f:
                f.write("<FictionBook/>")
            host = _FakeDeliverySettingsHost()
            try:
                host.app_settings["device_sync_mode"] = "mtp"
                host.app_settings["output_format"] = "epub"
                with (
                    patch.object(
                        deliv_sc_mod,
                        "check_sync_format_compatibility",
                        return_value={"compatible": False, "recommended": "kfx", "supported": ["kfx", "azw3"]},
                    ),
                    patch.object(deliv_sc_mod, "show_themed_confirm", return_value=True) as mock_confirm,
                ):
                    host.send_to_reader_clicked(
                        target_items=[{"path": fb2_path, "meta": {"title": "Book", "author": "Author"}}]
                    )
                    mock_confirm.assert_called_once()
                    self.assertEqual(host.format_changes, ["kfx"])
                    self.assertEqual(len(host.conversion_calls), 1)
                    items, sync_params = host.conversion_calls[0]
                    self.assertEqual(len(items), 1)
                    self.assertEqual(sync_params["device_id"], "mtp-dev-42")
                    self.assertEqual(sync_params["source_dir"], tmp)
            finally:
                host.deleteLater()

    def test_run_device_sync_forwards_device_id_and_handles_protected_dir_and_cancel(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            host = _FakeDeliverySettingsHost()
            try:
                # 1. Защищённая директория → диалог прав, воркер не запускается
                with (
                    patch.object(deliv_sc_mod, "check_directory_access", return_value={"protected": True}),
                    patch.object(host, "_show_sync_permission_dialog") as mock_perm,
                    patch.object(deliv_sc_mod, "DeviceSyncWorker", _FakeDeviceSyncWorker),
                ):
                    host.run_device_sync(dry_run=True, source_dir_override=tmp, explicit_files=[])
                    mock_perm.assert_called_once_with(tmp, dry_run=True)
                    self.assertEqual(len(_FakeDeviceSyncWorker.instances), 0)

                # 2. Успешный запуск → проброс device_id, закрытие диалога и deleteLater
                with (
                    patch.object(deliv_sc_mod, "check_directory_access", return_value={"protected": False}),
                    patch.object(deliv_sc_mod, "ConversionProgressDialog", _FakeProgressDlg),
                    patch.object(deliv_sc_mod, "DeviceSyncWorker", _FakeDeviceSyncWorker),
                    patch.object(deliv_sc_mod, "show_themed_message") as mock_msg,
                ):
                    host.run_device_sync(dry_run=True, source_dir_override=tmp, explicit_files=[])
                    self.assertEqual(len(_FakeDeviceSyncWorker.instances), 1)
                    w = _FakeDeviceSyncWorker.instances[0]
                    self.assertEqual(w.kwargs["device_id"], "mtp-dev-42")
                    self.assertTrue(w.deleted)
                    self.assertTrue(_FakeProgressDlg.instances[0].closed)
                    self.assertTrue(_FakeProgressDlg.instances[0].deleted)
                    self.assertTrue(host.btn_sync_now.isEnabled())
                    mock_msg.assert_called_once()
                    self.assertEqual(mock_msg.call_args[0][3], "info")

                # 3. Отмена синхронизации подавляет итоговое окно
                _FakeDeviceSyncWorker.auto_finish_result = None
                with (
                    patch.object(deliv_sc_mod, "check_directory_access", return_value={"protected": False}),
                    patch.object(deliv_sc_mod, "ConversionProgressDialog", _FakeProgressDlg),
                    patch.object(deliv_sc_mod, "DeviceSyncWorker", _FakeDeviceSyncWorker),
                    patch.object(deliv_sc_mod, "show_themed_message") as mock_msg,
                ):
                    host.run_device_sync(dry_run=False, source_dir_override=tmp, explicit_files=[])
                    w = _FakeDeviceSyncWorker.instances[-1]
                    _FakeProgressDlg.instances[-1].cancel_requested.emit()
                    self.assertTrue(w.cancelled)
                    w.finished_sync.emit(False, "Cancelled", False)
                    mock_msg.assert_not_called()
            finally:
                host.deleteLater()

    def test_device_profile_switch_updates_delivery_mode_and_widgets(self) -> None:
        from ui.controllers.settings_controller import SettingsController

        class _ProfileHost(QWidget, SettingsController):
            def __init__(self) -> None:
                super().__init__()
                self.app_settings: dict[str, object] = {
                    "device_profile": "custom",
                    "output_format": "kfx",
                    "device_sync_mode": "mtp",
                }
                self.device_profile_combo = QComboBox(self)
                for p in ("custom", "kindle", "kobo", "pocketbook", "onyx_boox", "remarkable", "pdf"):
                    self.device_profile_combo.addItem(p, p)
                self.device_sync_mode_combo = QComboBox(self)
                for m in ("mtp", "usb", "folder", "remarkable", "webdav", "sftp", "koreader"):
                    self.device_sync_mode_combo.addItem(m, m)
                self.btn_choose_sync_target = QPushButton("Choose", self)

            def save_app_settings(self) -> None:
                pass

            def update_fbc_config_file(self) -> None:
                pass

            def update_header_status(self) -> None:
                pass

            def _refresh_all_target_filenames(self) -> None:
                pass

            def _refresh_filename_builder_preview(self) -> None:
                pass

            def refresh_settings_visibility(self) -> None:
                pass

            def refresh_preview(self) -> None:
                pass

        host = _ProfileHost()
        try:
            expected = [
                ("remarkable", "remarkable", False),
                ("kobo", "usb", False),
                ("pocketbook", "usb", False),
                ("onyx_boox", "mtp", False),
                ("kindle", "mtp", False),
                ("pdf", "folder", True),
            ]
            for prof, expected_mode, folder_btn_enabled in expected:
                host.on_device_profile_changed(prof)
                self.assertEqual(host.app_settings["device_sync_mode"], expected_mode, f"profile={prof}")
                self.assertEqual(host.device_sync_mode_combo.currentData(), expected_mode, f"combo profile={prof}")
                self.assertEqual(host.btn_choose_sync_target.isEnabled(), folder_btn_enabled, f"btn profile={prof}")
        finally:
            host.deleteLater()


if __name__ == "__main__":
    unittest.main()
