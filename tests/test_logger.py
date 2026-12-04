import json
import logging
import os
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from core import logger as log_mod


class TestDebugLogging(unittest.TestCase):
    def tearDown(self):
        log_mod.set_debug_logging(False)

    def test_collect_system_diagnostics_contains_env_and_app_info(self):
        text = log_mod.collect_system_diagnostics({"App": "FBC GUI v2.13", "Format": "epub3"})
        self.assertIn("FBC GUI Debug Diagnostics", text)
        self.assertIn("OS / Platform:", text)
        self.assertIn("Python:", text)
        self.assertIn("SQLite:", text)
        self.assertIn("App: FBC GUI v2.13", text)
        self.assertIn("Format: epub3", text)

    def test_format_all_threads_dump_includes_current_thread(self):
        dump = log_mod.format_all_threads_dump()
        self.assertIn("Active Python Threads Stack Dump", dump)
        self.assertIn(threading.current_thread().name, dump)
        self.assertIn("test_format_all_threads_dump_includes_current_thread", dump)

    def test_set_debug_logging_toggles_level_and_hooks(self):
        orig_sys_hook = sys.excepthook
        orig_thread_hook = getattr(threading, "excepthook", None)
        root = logging.getLogger("fbc_gui")

        with patch.dict(os.environ, {"FBC_GUI_DISABLE_FILE_LOG": "1"}):
            log_mod.set_debug_logging(True, app_info={"App": "TestApp"})
            self.assertTrue(log_mod.is_debug_logging_enabled())
            self.assertEqual(root.level, logging.DEBUG)
            self.assertIs(sys.excepthook, log_mod._debug_sys_excepthook)
            if orig_thread_hook is not None:
                self.assertIs(threading.excepthook, log_mod._debug_threading_excepthook)

            log_mod.set_debug_logging(False)
            self.assertFalse(log_mod.is_debug_logging_enabled())
            self.assertEqual(root.level, logging.INFO)
            self.assertIs(sys.excepthook, orig_sys_hook)
            if orig_thread_hook is not None:
                self.assertIs(threading.excepthook, orig_thread_hook)

    def test_debug_excepthook_logs_traceback_and_thread_dump(self):
        captured = []

        class _ListHandler(logging.Handler):
            def emit(self, record):
                captured.append(self.format(record))

        handler = _ListHandler()
        root = logging.getLogger("fbc_gui")
        root.addHandler(handler)
        try:
            with patch.dict(os.environ, {"FBC_GUI_DISABLE_FILE_LOG": "1"}):
                log_mod.set_debug_logging(True)
                with patch.object(log_mod, "_ORIG_SYS_EXCEPTHOOK", None):
                    try:
                        raise RuntimeError("boom-debug-test")
                    except RuntimeError as exc:
                        log_mod._debug_sys_excepthook(type(exc), exc, exc.__traceback__)
        finally:
            root.removeHandler(handler)

        joined = "\n".join(captured)
        self.assertIn("UNHANDLED EXCEPTION in main thread", joined)
        self.assertIn("RuntimeError: boom-debug-test", joined)
        self.assertIn("Active Python Threads Stack Dump", joined)

    def test_read_startup_debug_flag(self):
        import fbc_gui

        with tempfile.TemporaryDirectory() as tmp:
            sp = os.path.join(tmp, "settings.json")
            self.assertFalse(fbc_gui._read_startup_debug_flag(sp))
            with open(sp, "w", encoding="utf-8") as f:
                json.dump({"debug_logging": "true"}, f)
            self.assertTrue(fbc_gui._read_startup_debug_flag(sp))
            with open(sp, "w", encoding="utf-8") as f:
                json.dump({"debug_logging": "false"}, f)
            self.assertFalse(fbc_gui._read_startup_debug_flag(sp))

    def test_faulthandler_uses_dedicated_crash_log_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            main_log = os.path.join(tmp, "fbc_gui.log")
            expected_crash = os.path.join(tmp, "fbc_gui_crash.log")
            orig_log_path = log_mod._LOG_FILE_PATH
            try:
                log_mod._LOG_FILE_PATH = main_log
                self.assertEqual(log_mod.get_crash_log_file_path(), expected_crash)
                with patch.dict(os.environ, {"FBC_GUI_DISABLE_FILE_LOG": "0"}):
                    log_mod._enable_faulthandler()
                    self.assertIsNotNone(log_mod._FAULTHANDLER_FILE)
                    self.assertEqual(os.path.abspath(log_mod._FAULTHANDLER_FILE.name), os.path.abspath(expected_crash))
                    self.assertTrue(os.path.isfile(expected_crash))
                    log_mod._disable_faulthandler()
                    self.assertIsNone(log_mod._FAULTHANDLER_FILE)
            finally:
                log_mod._disable_faulthandler()
                log_mod._LOG_FILE_PATH = orig_log_path

    def test_home_path_mask_filter_masks_child_logger_records_on_handler(self):
        home = os.path.expanduser("~")
        if not home or len(home) <= 3:
            self.skipTest("Home path too short to mask")
        captured = []

        class _ListHandler(logging.Handler):
            def emit(self, record):
                captured.append(self.format(record))

        handler = _ListHandler()
        handler.addFilter(log_mod._HomePathMaskFilter())
        root = logging.getLogger("fbc_gui")
        root.addHandler(handler)
        try:
            log_mod.get_logger("app").info("Opening %s/Books/demo.fb2", home)
            log_mod.get_logger("crash").error("Crash at %s/secret.fb2", home)
        finally:
            root.removeHandler(handler)

        self.assertEqual(len(captured), 2)
        for line in captured:
            self.assertNotIn(home, line)
            self.assertIn("~/", line)


    def test_home_path_mask_formatter_masks_paths_in_exc_info_traceback(self):
        import logging

        home = os.path.expanduser("~")
        secret_fp = os.path.join(home, "private_books", "secret.fb2")
        fmt = log_mod._HomePathMaskFormatter("%(levelname)s: %(message)s")

        try:
            raise FileNotFoundError(f"Missing file at {secret_fp}")
        except FileNotFoundError:
            exc_info = sys.exc_info()

        record = logging.LogRecord(
            name="fbc_gui.test",
            level=logging.ERROR,
            pathname=__file__,
            lineno=1,
            msg="Operation failed",
            args=(),
            exc_info=exc_info,
        )
        rendered = fmt.format(record)
        self.assertNotIn(home, rendered)
        self.assertIn("~/private_books/secret.fb2".replace("/", os.sep), rendered)

    def test_crash_log_masking_for_diagnostic_export(self):
        home = os.path.expanduser("~")
        if not home or len(home) <= 3:
            self.skipTest("Home path too short to mask")
        with tempfile.TemporaryDirectory() as tmp:
            crash_path = os.path.join(tmp, "fbc_gui_crash.log")
            raw_content = f"Fatal error in {os.path.join(home, 'Books', 'test.fb2')}\n"
            with open(crash_path, "w", encoding="utf-8") as fh:
                fh.write(raw_content)

            exported = log_mod.read_masked_crash_log(crash_path)
            self.assertNotIn(home, exported)
            self.assertIn("~", exported)

            self.assertTrue(log_mod.mask_crash_log_file(crash_path))
            with open(crash_path, encoding="utf-8") as fh:
                on_disk = fh.read()
            self.assertNotIn(home, on_disk)
            self.assertIn("~", on_disk)


if __name__ == "__main__":
    unittest.main()
