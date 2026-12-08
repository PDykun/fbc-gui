import json
import os
import plistlib
import tempfile
import unittest
import zipfile
from unittest.mock import MagicMock, patch

from PyQt6.QtWidgets import QApplication

from core.autostart import (
    WINDOWS_RUN_VALUE_NAME,
    format_windows_run_command,
    get_autostart_program_arguments,
    is_autostart_enabled,
    set_autostart_enabled,
)
from core.config import get_default_app_settings
from core.notifier import _escape_applescript_string, send_system_notification
from core.presets import save_preset
from core.watch_folder import (
    PRESET_CURRENT_TOKEN,
    WatchFolderManager,
    WatchStateStore,
    apply_post_action,
    build_isolated_conversion_env,
    is_file_readable_and_ready,
    is_ignored_watch_path,
    normalize_watch_rules,
)

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class _FakeWinreg:
    HKEY_CURRENT_USER = object()
    KEY_READ = 1
    KEY_SET_VALUE = 2
    REG_SZ = 1

    def __init__(self):
        self.values = {}

    class _KeyCtx:
        def __init__(self, store):
            self.store = store

        def __enter__(self):
            return self.store

        def __exit__(self, *args):
            return False

    def OpenKey(self, root, path, reserved, access):
        return self._KeyCtx(self.values)

    def QueryValueEx(self, key, name):
        if name not in key:
            raise FileNotFoundError(name)
        return key[name], self.REG_SZ

    def SetValueEx(self, key, name, reserved, reg_type, value):
        key[name] = value

    def DeleteValue(self, key, name):
        if name not in key:
            raise FileNotFoundError(name)
        del key[name]


def _scan_rules_sync(mgr):
    """Запускает актуальный цикл сканирования WatchFolderManager.scan_all_rules() и ждёт завершения воркера."""
    from PyQt6.QtWidgets import QApplication

    was_running = mgr._running
    mgr._running = True
    try:
        mgr.scan_all_rules()
        worker = mgr._scan_worker
        if worker is not None:
            worker.wait(5000)
        app = QApplication.instance()
        if app is not None:
            app.processEvents()
    finally:
        mgr._running = was_running


class TestWatchFolderAndTray(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication([])

    def test_default_settings_have_autostart_disabled_and_watch_keys(self):
        defaults = get_default_app_settings()
        self.assertEqual(defaults["autostart_enabled"], "false")
        self.assertEqual(defaults["tray_enabled"], "false")
        self.assertEqual(defaults["tray_minimize_on_close"], "false")
        self.assertEqual(defaults["tray_hide_dock_macos"], "false")
        self.assertEqual(defaults["watch_notifications_enabled"], "true")
        self.assertEqual(defaults["watch_folders"], [])

    def test_normalize_watch_rules_supports_multiple_folders_and_dedups_ids(self):
        rules = normalize_watch_rules([
            {"id": "dup", "folder": "/tmp/ToKindle", "delivery_mode": "email", "post_action": "trash"},
            {"id": "dup", "folder": "/tmp/ToKobo", "delivery_mode": "invalid", "post_action": "weird"},
            {"folder": ""},  # должен быть отфильтрован
        ])
        self.assertEqual(len(rules), 2)
        self.assertNotEqual(rules[0]["id"], rules[1]["id"])
        self.assertEqual(rules[0]["name"], "ToKindle")
        self.assertEqual(rules[0]["delivery_mode"], "email")
        self.assertEqual(rules[0]["post_action"], "trash")
        self.assertEqual(rules[1]["delivery_mode"], "folder")
        self.assertEqual(rules[1]["post_action"], "move_processed")

    def test_ignore_temp_hidden_and_internal_subdirs(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertTrue(is_ignored_watch_path(os.path.join(tmp, ".DS_Store"), tmp))
            self.assertTrue(is_ignored_watch_path(os.path.join(tmp, "._book.fb2"), tmp))
            self.assertTrue(is_ignored_watch_path(os.path.join(tmp, "book.fb2.crdownload"), tmp))
            self.assertTrue(is_ignored_watch_path(os.path.join(tmp, "book.zip.part"), tmp))
            self.assertTrue(is_ignored_watch_path(os.path.join(tmp, "Processed", "book.fb2"), tmp))
            self.assertTrue(is_ignored_watch_path(os.path.join(tmp, "Failed", "book.fb2"), tmp))
            self.assertTrue(is_ignored_watch_path(os.path.join(tmp, "Converted", "book.epub"), tmp))
            self.assertFalse(is_ignored_watch_path(os.path.join(tmp, "book.fb2"), tmp))
            self.assertFalse(is_ignored_watch_path(os.path.join(tmp, "sub", "book.zip"), tmp))

    def test_file_readability_and_zip_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            empty_fb2 = os.path.join(tmp, "empty.fb2")
            open(empty_fb2, "wb").close()
            self.assertFalse(is_file_readable_and_ready(empty_fb2))

            good_fb2 = os.path.join(tmp, "good.fb2")
            with open(good_fb2, "wb") as fh:
                fh.write(b"<FictionBook></FictionBook>")
            self.assertTrue(is_file_readable_and_ready(good_fb2))

            broken_zip = os.path.join(tmp, "broken.zip")
            with open(broken_zip, "wb") as fh:
                fh.write(b"not a zip at all")
            self.assertFalse(is_file_readable_and_ready(broken_zip))

            good_zip = os.path.join(tmp, "good.zip")
            with zipfile.ZipFile(good_zip, "w") as zf:
                zf.writestr("book.fb2", "<FictionBook/>")
            self.assertTrue(is_file_readable_and_ready(good_zip))

    def test_watch_state_store_persistence_and_prune(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_path = os.path.join(tmp, "watch_state.json")
            fp = os.path.join(tmp, "novel.fb2")
            store = WatchStateStore(state_path)
            self.assertFalse(store.is_processed("r1", fp, 100, 1234.5))
            store.mark_processed("r1", fp, 100, 1234.5, status="ok")
            store.mark_processed("r_old", fp, 100, 1234.5, status="ok")

            reloaded = WatchStateStore(state_path)
            self.assertTrue(reloaded.is_processed("r1", fp, 100, 1234.5))
            self.assertFalse(reloaded.is_processed("r1", fp, 200, 1234.5))
            reloaded.prune_unknown_rules(["r1"])
            self.assertFalse(reloaded.is_processed("r_old", fp, 100, 1234.5))

    def test_apply_post_action_collision_and_failed(self):
        with tempfile.TemporaryDirectory() as tmp:
            b1 = os.path.join(tmp, "book.fb2")
            with open(b1, "w", encoding="utf-8") as fh:
                fh.write("v1")
            dst1 = apply_post_action(b1, tmp, "move_processed", success=True)
            self.assertTrue(os.path.isfile(dst1))
            self.assertEqual(os.path.basename(os.path.dirname(dst1)), "Processed")

            # Коллизия имён в Processed/
            b2 = os.path.join(tmp, "book.fb2")
            with open(b2, "w", encoding="utf-8") as fh:
                fh.write("v2")
            dst2 = apply_post_action(b2, tmp, "move_processed", success=True)
            self.assertNotEqual(dst1, dst2)
            self.assertIn("(2)", os.path.basename(dst2))

            # Ошибка -> Failed/
            b3 = os.path.join(tmp, "bad.fb2")
            with open(b3, "w", encoding="utf-8") as fh:
                fh.write("bad")
            dst3 = apply_post_action(b3, tmp, "move_processed", success=False)
            self.assertEqual(os.path.basename(os.path.dirname(dst3)), "Failed")

            # keep -> файл остаётся на месте
            b4 = os.path.join(tmp, "stay.fb2")
            with open(b4, "w", encoding="utf-8") as fh:
                fh.write("stay")
            dst4 = apply_post_action(b4, tmp, "keep", success=True)
            self.assertEqual(dst4, b4)
            self.assertTrue(os.path.isfile(b4))

    def test_isolated_preset_env_does_not_mutate_main_settings(self):
        with tempfile.TemporaryDirectory() as tmp:
            presets_dir = os.path.join(tmp, "presets")
            env_dir = os.path.join(tmp, "env")
            base_cfg = os.path.join(REPO_ROOT, "config.yaml")
            base_css = os.path.join(REPO_ROOT, "ebook_styles.css")
            base_settings = get_default_app_settings()
            base_settings["output_format"] = "epub3"

            preset_settings = dict(base_settings)
            preset_settings["output_format"] = "kfx"
            save_preset(presets_dir, "Kindle Fast", preset_settings, "body { color: black; }")

            merged, tmp_cfg, tmp_css, style_params = build_isolated_conversion_env(
                env_dir,
                base_cfg,
                base_css,
                os.path.join(REPO_ROOT, "fonts"),
                base_settings,
                presets_dir,
                "Kindle Fast",
            )
            self.assertEqual(base_settings["output_format"], "epub3")
            self.assertEqual(merged["output_format"], "kfx")
            self.assertTrue(os.path.isfile(tmp_cfg))
            self.assertTrue(os.path.isfile(tmp_css))
            with open(tmp_css, encoding="utf-8") as fh:
                self.assertIn("body { color: black; }", fh.read())
            self.assertIn("h1_sz", style_params)

    def test_autostart_macos_and_windows_backends(self):
        with tempfile.TemporaryDirectory() as tmp:
            plist_path = os.path.join(tmp, "eu.pashka.fbc-gui.plist")
            self.assertFalse(is_autostart_enabled(platform="darwin", macos_plist_path=plist_path))
            ok, err = set_autostart_enabled(
                True,
                platform="darwin",
                macos_plist_path=plist_path,
                program_args=["/Applications/FBC GUI.app/Contents/MacOS/FBC GUI", "--minimized"],
            )
            self.assertTrue(ok, err)
            self.assertTrue(is_autostart_enabled(platform="darwin", macos_plist_path=plist_path))
            with open(plist_path, "rb") as fh:
                data = plistlib.load(fh)
            self.assertEqual(data["ProgramArguments"][-1], "--minimized")
            self.assertTrue(data["RunAtLoad"])

            ok, err = set_autostart_enabled(False, platform="darwin", macos_plist_path=plist_path)
            self.assertTrue(ok, err)
            self.assertFalse(os.path.exists(plist_path))

        fake_wr = _FakeWinreg()
        self.assertFalse(is_autostart_enabled(platform="win32", winreg_module=fake_wr))
        ok, err = set_autostart_enabled(
            True,
            platform="win32",
            winreg_module=fake_wr,
            program_args=[r"C:\Program Files\FBC GUI\FBC_GUI.exe", "--minimized"],
        )
        self.assertTrue(ok, err)
        self.assertTrue(is_autostart_enabled(platform="win32", winreg_module=fake_wr))
        self.assertIn("--minimized", fake_wr.values[WINDOWS_RUN_VALUE_NAME])
        self.assertIn('"C:\\Program Files\\FBC GUI\\FBC_GUI.exe"', fake_wr.values[WINDOWS_RUN_VALUE_NAME])
        ok, err = set_autostart_enabled(False, platform="win32", winreg_module=fake_wr)
        self.assertTrue(ok, err)
        self.assertFalse(is_autostart_enabled(platform="win32", winreg_module=fake_wr))

        cmd_str = format_windows_run_command(get_autostart_program_arguments(platform="win32", frozen=True, executable=r"C:\App Dir\FBC_GUI.exe"))
        self.assertIn("--minimized", cmd_str)

    def test_notifier_sanitization_and_tray_fallback(self):
        escaped = _escape_applescript_string('Line 1\n"Quote" \\ Path')
        self.assertNotIn("\n", escaped)
        self.assertIn('\\"Quote\\"', escaped)
        self.assertIn("\\\\", escaped)

        mock_tray = MagicMock()
        mock_tray.isVisible.return_value = True
        mock_tray.supportsMessages.return_value = True
        with patch("core.notifier.sys.platform", "win32"):
            sent = send_system_notification("FBC GUI", "Done: 2 books", tray_icon=mock_tray)
        self.assertTrue(sent)
        mock_tray.showMessage.assert_called_once()

    def test_watch_manager_tracks_multiple_rules_and_missing_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            dir_a = os.path.join(tmp, "ToKindle")
            dir_b = os.path.join(tmp, "ToKobo")
            os.makedirs(dir_a)
            os.makedirs(dir_b)
            missing_dir = os.path.join(tmp, "DoesNotExist")

            mgr = WatchFolderManager(
                base_dir=tmp,
                get_fbc_cmd=lambda: "",
                get_app_settings=get_default_app_settings,
                fbc_config_path=os.path.join(REPO_ROOT, "config.yaml"),
                css_path=os.path.join(REPO_ROOT, "ebook_styles.css"),
                fonts_dir=os.path.join(REPO_ROOT, "fonts"),
                presets_dir=os.path.join(tmp, "presets"),
            )
            mgr.set_rules([
                {"id": "r1", "enabled": True, "folder": dir_a, "preset_name": PRESET_CURRENT_TOKEN},
                {"id": "r2", "enabled": True, "folder": dir_b, "preset_name": PRESET_CURRENT_TOKEN},
                {"id": "r3", "enabled": True, "folder": missing_dir, "preset_name": PRESET_CURRENT_TOKEN},
            ])
            self.assertEqual(mgr.active_rules_count(), 3)
            self.assertEqual(mgr.get_rule_status("r1"), "active")
            self.assertEqual(mgr.get_rule_status("r2"), "active")
            self.assertEqual(mgr.get_rule_status("r3"), "missing")

            mgr.set_paused(True)
            self.assertTrue(mgr.paused)
            mgr.stop()

    def test_watch_locale_keys_parity_and_no_cli_flags(self):
        with open(os.path.join(REPO_ROOT, "locales", "ru.json"), encoding="utf-8") as fh:
            ru = json.load(fh)["watch"]
        with open(os.path.join(REPO_ROOT, "locales", "en.json"), encoding="utf-8") as fh:
            en = json.load(fh)["watch"]
        self.assertEqual(set(ru.keys()), set(en.keys()))
        for lang_map in (ru, en):
            for k, val in lang_map.items():
                self.assertNotIn("--minimized", val, f"CLI flag leaked into {k}")
                self.assertNotIn("--debug", val, f"CLI flag leaked into {k}")

    def test_watch_state_store_batch_saves_once_and_backoff_skips_rescan(self):
        from core.device_sync import DEVICE_SYNC_EXEC_LOCK as SYNC_LOCK
        from core.watch_folder import DEVICE_SYNC_EXEC_LOCK as WF_LOCK

        self.assertIs(SYNC_LOCK, WF_LOCK)

        with tempfile.TemporaryDirectory() as tmp:
            state_path = os.path.join(tmp, "watch_state.json")
            store = WatchStateStore(state_path)
            with patch.object(store, "save", wraps=store.save) as spy_save:
                store.mark_processed_batch(
                    "r1",
                    [
                        {"path": os.path.join(tmp, "a.fb2"), "size": 10, "mtime": 1.0, "status": "ok"},
                        {"path": os.path.join(tmp, "b.fb2"), "size": 20, "mtime": 2.0, "status": "ok"},
                        {"path": os.path.join(tmp, "c.fb2"), "size": 30, "mtime": 3.0, "status": "error", "error": "fail"},
                    ],
                )
            spy_save.assert_called_once()
            self.assertTrue(store.is_processed("r1", os.path.join(tmp, "b.fb2"), 20, 2.0))

            watch_dir = os.path.join(tmp, "inbox")
            os.makedirs(watch_dir)
            book_fp = os.path.join(watch_dir, "retry.fb2")
            with open(book_fp, "wb") as fh:
                fh.write(b"<FictionBook/>")
            st = os.stat(book_fp)

            mgr = WatchFolderManager(
                base_dir=tmp,
                get_fbc_cmd=lambda: "",
                get_app_settings=get_default_app_settings,
                fbc_config_path=os.path.join(REPO_ROOT, "config.yaml"),
                css_path=os.path.join(REPO_ROOT, "ebook_styles.css"),
                fonts_dir=os.path.join(REPO_ROOT, "fonts"),
                presets_dir=os.path.join(tmp, "presets"),
            )
            rule = {"id": "r_sync", "enabled": True, "folder": watch_dir, "delivery_mode": "device_sync"}
            mgr.set_rules([rule])
            mgr._on_job_finished({
                "rule_id": "r_sync",
                "rule_name": "inbox",
                "delivery_mode": "device_sync",
                "cancelled": False,
                "processed_sources": [
                    {"path": book_fp, "size": st.st_size, "mtime": st.st_mtime, "ok": False, "error": "no device"}
                ],
            })
            mgr._pending_files.clear()
            _scan_rules_sync(mgr)
            self.assertEqual(mgr._pending_files, {})
            mgr.stop()

    def test_macos_osascript_notifier_reaps_subprocess(self):
        from core.notifier import _send_macos_osascript_notification

        fake_proc = MagicMock()
        with patch("core.notifier.subprocess.Popen", return_value=fake_proc) as popen_mock, \
             patch("core.notifier._reap_process_async") as reap_mock:
            ok = _send_macos_osascript_notification("FBC GUI", "Done")
        self.assertTrue(ok)
        popen_mock.assert_called_once()
        reap_mock.assert_called_once_with(fake_proc)

    def test_autostart_macos_rejects_corrupted_or_stale_plist(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad_plist = os.path.join(tmp, "corrupt.plist")
            with open(bad_plist, "wb") as fh:
                fh.write(b"not-a-plist")
            self.assertFalse(is_autostart_enabled(platform="darwin", macos_plist_path=bad_plist))

            stale_plist = os.path.join(tmp, "stale.plist")
            ok, _ = set_autostart_enabled(
                True,
                platform="darwin",
                macos_plist_path=stale_plist,
                program_args=[os.path.join(tmp, "missing_app_bin"), "--minimized"],
            )
            self.assertTrue(ok)
            self.assertFalse(
                is_autostart_enabled(platform="darwin", macos_plist_path=stale_plist, verify_executable=True)
            )

    def test_watch_scan_worker_scans_recursive_dir_off_main_thread(self):
        from core.watch_folder import WatchScanWorker

        with tempfile.TemporaryDirectory() as tmp:
            sub = os.path.join(tmp, "nested")
            os.makedirs(sub)
            book = os.path.join(sub, "deep.fb2")
            with open(book, "wb") as fh:
                fh.write(b"<FictionBook/>")
            ignored_dir = os.path.join(tmp, "Processed")
            os.makedirs(ignored_dir)
            with open(os.path.join(ignored_dir, "done.fb2"), "wb") as fh:
                fh.write(b"<FictionBook/>")

            captured = []
            worker = WatchScanWorker([{"id": "r_rec", "folder": tmp, "recursive": True}])
            worker.scan_finished.connect(captured.append)
            worker.run()
            self.assertEqual(len(captured), 1)
            res = captured[0][0]
            self.assertEqual(res["status"], "ok")
            self.assertIn(book, res["files"])
            self.assertFalse(any("Processed" in p for p in res["files"]))

    def test_delete_watch_folder_clicked_passes_confirm_label_and_removes_rule(self):
        from PyQt6.QtWidgets import QDialog, QTableWidget, QWidget

        from ui.controllers.tray_controller import TrayWatchController

        class _DummyHost(QWidget, TrayWatchController):
            def __init__(self, watch_dir):
                super().__init__()
                self.app_settings = {
                    "watch_folders": [
                        {"id": "r_del", "enabled": True, "name": "Inbox", "folder": watch_dir}
                    ]
                }
                self.watch_table = QTableWidget(1, 6)
                self.watch_table.selectRow(0)
                self.watch_table.setCurrentCell(0, 1)
                self.watch_manager = MagicMock()
                self._tray_icon = None
                self._tray_menu = None
                self.saved = False

            def save_app_settings(self):
                self.saved = True

        with tempfile.TemporaryDirectory() as tmp:
            host = _DummyHost(tmp)
            with patch.object(QDialog, "exec", return_value=QDialog.DialogCode.Accepted):
                host.delete_watch_folder_clicked()
            self.assertTrue(host.saved)
            self.assertEqual(host.app_settings["watch_folders"], [])
            host.watch_manager.set_rules.assert_called_once_with([])
            host.watch_manager.stop.assert_called_once()

    def test_watch_table_uses_rounded_delegate_and_context_menu_actions(self):
        from PyQt6.QtCore import QPoint, Qt
        from PyQt6.QtWidgets import QMenu, QTableWidget, QWidget

        from ui.controllers.tray_controller import TrayWatchController
        from ui.theme import RoundedRowDelegate, refresh_widget_halos

        class _DummyHost(QWidget, TrayWatchController):
            def __init__(self, watch_dir):
                super().__init__()
                self.app_settings = {
                    "watch_folders": [
                        {"id": "r1", "enabled": True, "name": "Inbox", "folder": watch_dir}
                    ]
                }
                self.watch_table = QTableWidget(0, 6)
                self.watch_table_row_delegate = RoundedRowDelegate(self.watch_table)
                self.watch_table.setItemDelegate(self.watch_table_row_delegate)
                self.watch_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
                self.watch_manager = MagicMock()
                self.watch_manager.get_rule_status.return_value = "active"
                self._tray_icon = None
                self._tray_menu = None
                self.edited = False
                self.deleted = False

            def edit_watch_folder_clicked(self):
                self.edited = True

            def delete_watch_folder_clicked(self):
                self.deleted = True

        with tempfile.TemporaryDirectory() as tmp:
            host = _DummyHost(tmp)
            host.refresh_watch_folders_table()
            self.assertEqual(host.watch_table.rowCount(), 1)

            refresh_widget_halos(host, "@row-sel-start: #123456\n", mode="light")
            self.assertEqual(host.watch_table_row_delegate.tokens["row_sel_start"], "#123456")

            idx0 = host.watch_table.model().index(0, 1)
            pos = host.watch_table.visualRect(idx0).center()

            seen_labels = []

            def _fake_exec_edit(menu_self, _global_pos):
                seen_labels[:] = [a.text() for a in menu_self.actions() if not a.isSeparator()]
                return menu_self.actions()[0]

            with patch.object(QMenu, "exec", _fake_exec_edit):
                host.on_watch_table_context_menu(pos)
            self.assertEqual(len(seen_labels), 2)
            self.assertTrue(host.edited)
            self.assertFalse(host.deleted)
            self.assertEqual(host.watch_table.currentRow(), 0)

            def _fake_exec_delete(menu_self, _global_pos):
                non_sep = [a for a in menu_self.actions() if not a.isSeparator()]
                return non_sep[1]

            with patch.object(QMenu, "exec", _fake_exec_delete):
                host.on_watch_table_context_menu(pos)
            self.assertTrue(host.deleted)

            # Клик по пустой области таблицы не открывает меню
            with patch.object(QMenu, "exec") as mock_exec:
                host.on_watch_table_context_menu(QPoint(5, 500))
            mock_exec.assert_not_called()

    def test_watch_manager_in_flight_deduplicates_queued_and_running_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            watch_dir = os.path.join(tmp, "inbox")
            os.makedirs(watch_dir)
            book_fp = os.path.join(watch_dir, "novel.fb2")
            with open(book_fp, "wb") as fh:
                fh.write(b"<FictionBook/>")
            st = os.stat(book_fp)

            mgr = WatchFolderManager(
                base_dir=tmp,
                get_fbc_cmd=lambda: "",
                get_app_settings=get_default_app_settings,
                fbc_config_path=os.path.join(REPO_ROOT, "config.yaml"),
                css_path=os.path.join(REPO_ROOT, "ebook_styles.css"),
                fonts_dir=os.path.join(REPO_ROOT, "fonts"),
                presets_dir=os.path.join(tmp, "presets"),
            )
            rule = {"id": "r_dedup", "enabled": True, "folder": watch_dir, "preset_name": PRESET_CURRENT_TOKEN}
            mgr.set_rules([rule])
            mgr._running = True
            mgr._pending_files.clear()
            mgr._in_flight_files.clear()

            # 1. Имитируем стабильный файл и постановку в очередь (не запуская реальный воркер)
            key = ("r_dedup", os.path.normcase(os.path.abspath(book_fp)))
            mgr._pending_files[key] = {"path": book_fp, "size": st.st_size, "mtime": st.st_mtime, "stable": 0}
            with patch.object(mgr, "_start_next_job"):
                mgr._check_pending_stability()

            self.assertIn(key, mgr._in_flight_files)
            self.assertEqual(len(mgr._job_queue), 1)

            # 2. Повторное сканирование того же файла пока задача в очереди/работе не должно добавлять его в pending
            mgr._ingest_rule_candidates("r_dedup", watch_dir, [book_fp])
            self.assertNotIn(key, mgr._pending_files)

            # 3. Завершение задачи снимает ключ из _in_flight_files
            mgr._on_job_finished({
                "rule_id": "r_dedup",
                "rule_name": "inbox",
                "delivery_mode": "folder",
                "cancelled": True,
                "processed_sources": [{"path": book_fp, "size": st.st_size, "mtime": st.st_mtime, "ok": False}],
            })
            self.assertNotIn(key, mgr._in_flight_files)
            mgr.stop()

    def test_watch_manager_backs_off_permanently_unreadable_zip(self):
        with tempfile.TemporaryDirectory() as tmp:
            watch_dir = os.path.join(tmp, "inbox")
            os.makedirs(watch_dir)
            bad_zip = os.path.join(watch_dir, "corrupt.zip")
            with open(bad_zip, "wb") as fh:
                fh.write(b"not-a-valid-zip")
            st = os.stat(bad_zip)

            mgr = WatchFolderManager(
                base_dir=tmp,
                get_fbc_cmd=lambda: "",
                get_app_settings=get_default_app_settings,
                fbc_config_path=os.path.join(REPO_ROOT, "config.yaml"),
                css_path=os.path.join(REPO_ROOT, "ebook_styles.css"),
                fonts_dir=os.path.join(REPO_ROOT, "fonts"),
                presets_dir=os.path.join(tmp, "presets"),
            )
            rule = {"id": "r_bad", "enabled": True, "folder": watch_dir, "preset_name": PRESET_CURRENT_TOKEN}
            mgr.set_rules([rule])
            mgr._running = True
            key = ("r_bad", os.path.normcase(os.path.abspath(bad_zip)))
            mgr._pending_files[key] = {
                "path": bad_zip,
                "size": st.st_size,
                "mtime": st.st_mtime,
                "stable": 1,
                "unreadable_checks": 19,
            }
            mgr._check_pending_stability()
            self.assertNotIn(key, mgr._pending_files)
            self.assertIn(key, mgr._retry_backoff)
            mgr.stop()

    def test_watch_epub_supported_and_loop_prevention(self):
        from core.watch_folder import WatchJobWorker, is_supported_watch_book

        with tempfile.TemporaryDirectory() as tmp:
            watch_dir = os.path.join(tmp, "inbox")
            nested_out = os.path.join(watch_dir, "StyledEpub")
            os.makedirs(nested_out)

            # 1. .epub поддерживается и проверяется как ZIP
            bad_epub = os.path.join(watch_dir, "half.epub")
            with open(bad_epub, "wb") as fh:
                fh.write(b"partial-epub")
            self.assertTrue(is_supported_watch_book(bad_epub))
            self.assertFalse(is_file_readable_and_ready(bad_epub))
            os.remove(bad_epub)

            good_epub = os.path.join(watch_dir, "book.epub")
            with zipfile.ZipFile(good_epub, "w") as zf:
                zf.writestr("mimetype", b"application/epub+zip", compress_type=zipfile.ZIP_STORED)
            self.assertTrue(is_file_readable_and_ready(good_epub))

            # 2. Вложенная пользовательская output_dir игнорируется сканером
            out_inside_nested = os.path.join(nested_out, "book.epub")
            self.assertTrue(is_ignored_watch_path(out_inside_nested, watch_dir, output_dir=nested_out))
            self.assertFalse(is_ignored_watch_path(good_epub, watch_dir, output_dir=nested_out))

            # 3. Если output_dir == watch_dir и post_action == keep, сгенерированный .epub
            # помечается в WatchStateStore (status="generated") и НЕ попадает в повторную конвертацию
            gen_epub = os.path.join(watch_dir, "book.kepub.epub")
            with zipfile.ZipFile(gen_epub, "w") as zf:
                zf.writestr("mimetype", b"application/epub+zip", compress_type=zipfile.ZIP_STORED)
            st_src = os.stat(good_epub)

            mgr = WatchFolderManager(
                base_dir=tmp,
                get_fbc_cmd=lambda: "",
                get_app_settings=get_default_app_settings,
                fbc_config_path=os.path.join(REPO_ROOT, "config.yaml"),
                css_path=os.path.join(REPO_ROOT, "ebook_styles.css"),
                fonts_dir=os.path.join(REPO_ROOT, "fonts"),
                presets_dir=os.path.join(tmp, "presets"),
            )
            rule = {
                "id": "r_epub_loop",
                "enabled": True,
                "folder": watch_dir,
                "delivery_mode": "folder",
                "output_dir": watch_dir,
                "post_action": "keep",
            }
            mgr.set_rules([rule])
            mgr._on_job_finished({
                "rule_id": "r_epub_loop",
                "rule_name": "inbox",
                "delivery_mode": "folder",
                "cancelled": False,
                "converted_files": [gen_epub],
                "processed_sources": [
                    {"path": good_epub, "size": st_src.st_size, "mtime": st_src.st_mtime, "ok": True, "error": ""}
                ],
            })
            mgr._pending_files.clear()
            _scan_rules_sync(mgr)
            self.assertEqual(mgr._pending_files, {})
            mgr.stop()

            # 4. In-place перезапись (output == src) не переносит выходной файл в Processed/
            worker = WatchJobWorker(
                {"id": "r_inplace", "folder": watch_dir, "delivery_mode": "folder", "post_action": "move_processed"},
                [good_epub],
                fbc_cmd="",
                base_config_path="",
                base_css_path="",
                fonts_dir="",
                presets_dir="",
                base_dir=tmp,
                base_app_settings={},
            )
            summary = {"success_count": 0, "error_count": 0, "converted_files": [], "errors": [], "processed_sources": []}
            worker._finalize_watch_outcomes(
                summary,
                [(good_epub, st_src.st_size, st_src.st_mtime, [good_epub], "")],
                "folder",
                "",
            )
            self.assertTrue(os.path.isfile(good_epub))
            self.assertFalse(os.path.exists(os.path.join(watch_dir, "Processed", "book.epub")))

    def test_watch_output_dir_equals_watch_root_does_not_reprocess_generated_file(self):
        import core.watch_folder as wf_mod
        from core.watch_folder import WatchJobWorker

        with tempfile.TemporaryDirectory() as tmp:
            watch_dir = os.path.join(tmp, "inbox")
            os.makedirs(watch_dir)
            fake_fbc = os.path.join(tmp, "fbc")
            with open(fake_fbc, "wb") as fh:
                fh.write(b"fake")

            src_fb2 = os.path.join(watch_dir, "book.fb2")
            with open(src_fb2, "w", encoding="utf-8") as fh:
                fh.write(
                    '<?xml version="1.0" encoding="utf-8"?>'
                    "<FictionBook><description><title-info>"
                    "<author><first-name>Ivan</first-name><last-name>Petrov</last-name></author>"
                    "<book-title>Orbit</book-title><lang>ru</lang>"
                    "</title-info></description><body><section><p>Hello</p></section></body></FictionBook>"
                )

            settings = get_default_app_settings()
            settings["output_format"] = "epub"

            mgr = WatchFolderManager(
                base_dir=tmp,
                get_fbc_cmd=lambda: fake_fbc,
                get_app_settings=lambda: settings,
                fbc_config_path=os.path.join(REPO_ROOT, "config.yaml"),
                css_path=os.path.join(REPO_ROOT, "ebook_styles.css"),
                fonts_dir=os.path.join(REPO_ROOT, "fonts"),
                presets_dir=os.path.join(tmp, "presets"),
            )
            rule = {
                "id": "r_same_dir",
                "enabled": True,
                "folder": watch_dir,
                "delivery_mode": "folder",
                "output_dir": watch_dir,
                "post_action": "keep",
            }
            mgr.set_rules([rule])
            mgr._running = True
            mgr._pending_files.clear()
            mgr._in_flight_files.add(("r_same_dir", os.path.normcase(os.path.abspath(src_fb2))))

            created_path_box = []
            mid_scan_pending = []

            def _fake_convert(_fbc, _cfg, _base, _item, dest_dir, _fmt, *_a, **_kw):
                out_epub = os.path.join(dest_dir, "Petrov - Orbit.epub")
                with zipfile.ZipFile(out_epub, "w") as zf:
                    zf.writestr("mimetype", b"application/epub+zip", compress_type=zipfile.ZIP_STORED)
                created_path_box.append(out_epub)
                # Имитируем событие QFileSystemWatcher во время работы воркера (до job_finished)
                _scan_rules_sync(mgr)
                mid_scan_pending.append(dict(mgr._pending_files))
                return [out_epub]

            summaries = []
            worker = WatchJobWorker(
                mgr.rules[0],
                [src_fb2],
                fbc_cmd=fake_fbc,
                base_config_path=os.path.join(REPO_ROOT, "config.yaml"),
                base_css_path=os.path.join(REPO_ROOT, "ebook_styles.css"),
                fonts_dir=os.path.join(REPO_ROOT, "fonts"),
                presets_dir=os.path.join(tmp, "presets"),
                base_dir=tmp,
                base_app_settings=settings,
                on_output_path=mgr._register_in_flight_output,
            )
            worker.job_finished.connect(summaries.append)
            with patch.object(wf_mod, "convert_book_file", side_effect=_fake_convert):
                worker.run()

            self.assertEqual(len(created_path_box), 1)
            out_epub = created_path_box[0]
            # Во время записи выходного файла он уже должен быть в _ignored_outputs и не попадать в pending
            self.assertEqual(mid_scan_pending[0], {})

            # Даже если out_epub попал в очередь до _on_job_finished, _start_next_job обязан отфильтровать его по state_store
            mgr._job_queue.append((mgr.rules[0], [out_epub]))
            mgr._in_flight_files.add(("r_same_dir", os.path.normcase(os.path.abspath(out_epub))))
            with patch.object(wf_mod, "WatchJobWorker") as worker_cls:
                mgr._on_job_finished(summaries[0])
                worker_cls.assert_not_called()

            self.assertEqual(len(mgr._job_queue), 0)
            mgr._pending_files.clear()
            _scan_rules_sync(mgr)
            self.assertEqual(mgr._pending_files, {})
            mgr.stop()

    def test_watch_keep_with_write_back_source_records_updated_stat_and_prevents_loop(self):
        import core.watch_folder as wf_mod
        from core.watch_folder import WatchJobWorker

        with tempfile.TemporaryDirectory() as tmp:
            watch_dir = os.path.join(tmp, "inbox")
            os.makedirs(watch_dir)
            fake_fbc = os.path.join(tmp, "fbc")
            with open(fake_fbc, "wb") as fh:
                fh.write(b"fake")

            src_fb2 = os.path.join(watch_dir, "book.fb2")
            orig_xml = (
                '<?xml version="1.0" encoding="utf-8"?>'
                "<FictionBook><description><title-info>"
                "<author><first-name>Ivan</first-name><last-name>Petrov</last-name></author>"
                "<book-title>KeepTest</book-title><lang>ru</lang>"
                "</title-info></description><body><section><p>Short</p></section></body></FictionBook>"
            )
            with open(src_fb2, "w", encoding="utf-8") as fh:
                fh.write(orig_xml)
            st_before = os.stat(src_fb2)

            def _fake_prepare(item_data, _xml_bytes, _rule, *_a, **_kw):
                # Имитируем write_back_source=True: исходник перезаписан с новым размером и mtime
                updated_xml = orig_xml.replace("Short", "Short — enriched metadata and cover payload")
                with open(item_data["path"], "w", encoding="utf-8") as fh:
                    fh.write(updated_xml)
                os.utime(item_data["path"], (st_before.st_atime + 10, st_before.st_mtime + 10))
                return {
                    "repaired": False,
                    "enriched": True,
                    "cover_generated": False,
                    "matched_score": 0.99,
                    "written_back": True,
                }

            def _fake_convert(_fbc, _cfg, _base, _item, dest_dir, _fmt, *_a, **_kw):
                out_kfx = os.path.join(dest_dir, "KeepTest.kfx")
                with open(out_kfx, "wb") as fh:
                    fh.write(b"KFX")
                return [out_kfx]

            mgr = WatchFolderManager(
                base_dir=tmp,
                get_fbc_cmd=lambda: fake_fbc,
                get_app_settings=get_default_app_settings,
                fbc_config_path=os.path.join(REPO_ROOT, "config.yaml"),
                css_path=os.path.join(REPO_ROOT, "ebook_styles.css"),
                fonts_dir=os.path.join(REPO_ROOT, "fonts"),
                presets_dir=os.path.join(tmp, "presets"),
            )
            rule = {
                "id": "r_wb_keep",
                "enabled": True,
                "folder": watch_dir,
                "delivery_mode": "folder",
                "post_action": "keep",
                "write_back_source": True,
            }
            mgr.set_rules([rule])
            mgr._running = True
            mgr._pending_files.clear()

            summaries = []
            worker = WatchJobWorker(
                mgr.rules[0],
                [src_fb2],
                fbc_cmd=fake_fbc,
                base_config_path=os.path.join(REPO_ROOT, "config.yaml"),
                base_css_path=os.path.join(REPO_ROOT, "ebook_styles.css"),
                fonts_dir=os.path.join(REPO_ROOT, "fonts"),
                presets_dir=os.path.join(tmp, "presets"),
                base_dir=tmp,
                base_app_settings=get_default_app_settings(),
            )
            worker.job_finished.connect(summaries.append)
            with (
                patch.object(wf_mod, "prepare_watch_book_item", side_effect=_fake_prepare),
                patch.object(wf_mod, "convert_book_file", side_effect=_fake_convert),
            ):
                worker.run()

            st_after = os.stat(src_fb2)
            self.assertNotEqual(st_before.st_size, st_after.st_size)
            self.assertEqual(len(summaries), 1)
            rec = summaries[0]["processed_sources"][0]
            self.assertEqual(rec["size"], st_after.st_size)
            self.assertAlmostEqual(rec["mtime"], st_after.st_mtime, places=2)

            mgr._on_job_finished(summaries[0])
            self.assertTrue(mgr.state_store.is_processed("r_wb_keep", src_fb2, st_after.st_size, st_after.st_mtime))
            mgr._pending_files.clear()
            _scan_rules_sync(mgr)
            self.assertEqual(mgr._pending_files, {})
            mgr.stop()


    def test_watch_cancel_records_already_written_outputs_as_generated(self):
        import core.watch_folder as wf_mod
        from core.fb2_processor import ConversionCancelledError
        from core.watch_folder import WatchJobWorker

        with tempfile.TemporaryDirectory() as tmp:
            watch_dir = os.path.join(tmp, "inbox")
            os.makedirs(watch_dir)
            fake_fbc = os.path.join(tmp, "fbc")
            with open(fake_fbc, "wb") as fh:
                fh.write(b"fake")

            fb2_template = (
                '<?xml version="1.0" encoding="utf-8"?>'
                "<FictionBook><description><title-info>"
                "<author><first-name>Ivan</first-name><last-name>Petrov</last-name></author>"
                "<book-title>{title}</book-title><lang>ru</lang>"
                "</title-info></description><body><section><p>Text</p></section></body></FictionBook>"
            )
            src1 = os.path.join(watch_dir, "b1.fb2")
            src2 = os.path.join(watch_dir, "b2.fb2")
            with open(src1, "w", encoding="utf-8") as fh:
                fh.write(fb2_template.format(title="Book1"))
            with open(src2, "w", encoding="utf-8") as fh:
                fh.write(fb2_template.format(title="Book2"))

            settings = get_default_app_settings()
            settings["output_format"] = "epub"

            mgr = WatchFolderManager(
                base_dir=tmp,
                get_fbc_cmd=lambda: fake_fbc,
                get_app_settings=lambda: settings,
                fbc_config_path=os.path.join(REPO_ROOT, "config.yaml"),
                css_path=os.path.join(REPO_ROOT, "ebook_styles.css"),
                fonts_dir=os.path.join(REPO_ROOT, "fonts"),
                presets_dir=os.path.join(tmp, "presets"),
            )
            rule = {
                "id": "r_cancel_gen",
                "enabled": True,
                "folder": watch_dir,
                "delivery_mode": "folder",
                "output_dir": watch_dir,
                "post_action": "keep",
            }
            mgr.set_rules([rule])
            mgr._running = True

            calls = [0]
            written_out = []

            def _convert_then_cancel(_fbc, _cfg, _base, _item, dest_dir, _fmt, *_a, **_kw):
                calls[0] += 1
                if calls[0] == 1:
                    out_fp = os.path.join(dest_dir, "Petrov - Book1.epub")
                    with zipfile.ZipFile(out_fp, "w") as zf:
                        zf.writestr("mimetype", b"application/epub+zip", compress_type=zipfile.ZIP_STORED)
                    written_out.append(out_fp)
                    return [out_fp]
                raise ConversionCancelledError("Cancelled mid-batch")

            summaries = []
            worker = WatchJobWorker(
                mgr.rules[0],
                [src1, src2],
                fbc_cmd=fake_fbc,
                base_config_path=os.path.join(REPO_ROOT, "config.yaml"),
                base_css_path=os.path.join(REPO_ROOT, "ebook_styles.css"),
                fonts_dir=os.path.join(REPO_ROOT, "fonts"),
                presets_dir=os.path.join(tmp, "presets"),
                base_dir=tmp,
                base_app_settings=settings,
                on_output_path=mgr._register_in_flight_output,
            )
            worker.job_finished.connect(summaries.append)
            with patch.object(wf_mod, "convert_book_file", side_effect=_convert_then_cancel):
                worker.run()

            self.assertEqual(len(summaries), 1)
            self.assertTrue(summaries[0]["cancelled"])
            self.assertEqual(summaries[0]["converted_files"], written_out)

            mgr._on_job_finished(summaries[0])
            st_out = os.stat(written_out[0])
            self.assertTrue(
                mgr.state_store.is_processed("r_cancel_gen", written_out[0], st_out.st_size, st_out.st_mtime)
            )
            mgr.stop()

    def test_watch_device_sync_splits_convert_and_delivery_error_stages(self):
        from core.watch_folder import WatchJobWorker

        with tempfile.TemporaryDirectory() as tmp:
            watch_dir = os.path.join(tmp, "inbox")
            os.makedirs(watch_dir)
            bad_fb2 = os.path.join(watch_dir, "corrupt.fb2")
            good_fb2 = os.path.join(watch_dir, "good.fb2")
            for fp in (bad_fb2, good_fb2):
                with open(fp, "wb") as fh:
                    fh.write(b"<FictionBook/>")
            st_bad = os.stat(bad_fb2)
            st_good = os.stat(good_fb2)

            rule = {
                "id": "r_dev_split",
                "enabled": True,
                "folder": watch_dir,
                "delivery_mode": "device_sync",
                "post_action": "keep",
            }
            worker = WatchJobWorker(
                rule,
                [bad_fb2, good_fb2],
                fbc_cmd="",
                base_config_path="",
                base_css_path="",
                fonts_dir="",
                presets_dir="",
                base_dir=tmp,
                base_app_settings={},
            )
            summary = {
                "rule_id": "r_dev_split",
                "rule_name": "inbox",
                "delivery_mode": "device_sync",
                "cancelled": False,
                "success_count": 0,
                "error_count": 0,
                "converted_files": [],
                "errors": [],
                "processed_sources": [],
            }
            worker._finalize_watch_outcomes(
                summary,
                [
                    (bad_fb2, st_bad.st_size, st_bad.st_mtime, [], "XML syntax error", False),
                    (good_fb2, st_good.st_size, st_good.st_mtime, [os.path.join(tmp, "good.kfx")], "", False),
                ],
                "device_sync",
                "Reader not connected",
            )
            by_path = {rec["path"]: rec for rec in summary["processed_sources"]}
            self.assertEqual(by_path[bad_fb2]["error_stage"], "convert")
            self.assertEqual(by_path[good_fb2]["error_stage"], "delivery")

            mgr = WatchFolderManager(
                base_dir=tmp,
                get_fbc_cmd=lambda: "",
                get_app_settings=get_default_app_settings,
                fbc_config_path=os.path.join(REPO_ROOT, "config.yaml"),
                css_path=os.path.join(REPO_ROOT, "ebook_styles.css"),
                fonts_dir=os.path.join(REPO_ROOT, "fonts"),
                presets_dir=os.path.join(tmp, "presets"),
            )
            mgr.set_rules([rule])
            mgr._on_job_finished(summary)

            bad_key = ("r_dev_split", os.path.normcase(os.path.abspath(bad_fb2)))
            good_key = ("r_dev_split", os.path.normcase(os.path.abspath(good_fb2)))
            # Ошибка конвертации -> фиксируется в watch_state.json как error, БЕЗ retry_backoff
            self.assertNotIn(bad_key, mgr._retry_backoff)
            self.assertTrue(mgr.state_store.is_processed("r_dev_split", bad_fb2, st_bad.st_size, st_bad.st_mtime))
            # Ошибка доставки -> попадает в retry_backoff, НЕ помечается обработанной
            self.assertIn(good_key, mgr._retry_backoff)
            self.assertFalse(mgr.state_store.is_processed("r_dev_split", good_fb2, st_good.st_size, st_good.st_mtime))
            mgr.stop()

    def test_watch_manager_offloads_rewatch_and_non_recursive_scans_to_worker(self):
        import core.watch_folder as wf_mod

        with tempfile.TemporaryDirectory() as tmp:
            watch_dir = os.path.join(tmp, "inbox")
            sub_dir = os.path.join(watch_dir, "sub")
            os.makedirs(sub_dir)
            book = os.path.join(watch_dir, "book.fb2")
            with open(book, "wb") as fh:
                fh.write(b"<FictionBook/>")

            mgr = WatchFolderManager(
                base_dir=tmp,
                get_fbc_cmd=lambda: "",
                get_app_settings=get_default_app_settings,
                fbc_config_path=os.path.join(REPO_ROOT, "config.yaml"),
                css_path=os.path.join(REPO_ROOT, "ebook_styles.css"),
                fonts_dir=os.path.join(REPO_ROOT, "fonts"),
                presets_dir=os.path.join(tmp, "presets"),
            )
            rule = {"id": "r_async", "enabled": True, "folder": watch_dir, "recursive": False}
            mgr.set_rules([rule])

            with (
                patch.object(wf_mod.os, "listdir", side_effect=AssertionError("os.listdir must not run on UI thread")),
                patch.object(wf_mod.os, "walk", side_effect=AssertionError("os.walk must not run on UI thread")),
                patch.object(mgr, "_start_background_scan") as bg_mock,
            ):
                mgr._running = True
                mgr._rewatch_directories()
                mgr.scan_all_rules()

            self.assertEqual(bg_mock.call_count, 2)
            self.assertTrue(bg_mock.call_args_list[0].kwargs.get("collect_watch_dirs"))
            self.assertFalse(bg_mock.call_args_list[1].kwargs.get("collect_watch_dirs", False))

            # Проверяем доставку результатов фонового сканирования в UI-поток
            mgr._on_background_scan_finished([
                {
                    "rule_id": "r_async",
                    "folder": watch_dir,
                    "status": "ok",
                    "files": [book],
                    "watch_dirs": [watch_dir, sub_dir],
                }
            ])
            key = ("r_async", os.path.normcase(os.path.abspath(book)))
            self.assertIn(key, mgr._pending_files)
            self.assertIn(watch_dir, mgr._fs_watcher.directories())
            mgr.stop()


if __name__ == "__main__":
    unittest.main()
