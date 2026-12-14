"""Тесты Headless CLI (fbc_cli.py) и отсутствия жёсткой зависимости headless-ядра от PyQt6."""

import ast
import io
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

import fbc_cli
from core.version import __version__

# Модули core/, которые по дизайну являются Qt-обёртками (воркеры/трей/undo/монитор)
_QT_ONLY_CORE_MODULES = {
    "workers.py",
    "workers/__init__.py",
    "workers/import_workers.py",
    "workers/conversion_worker.py",
    "workers/device_sync_worker.py",
    "workers/ipc_manager.py",
    "undo_commands.py",
    "notifier.py",
    "reader_monitor.py",
}


class TestCoreHeadlessDecoupling(unittest.TestCase):
    def test_no_unguarded_top_level_pyqt6_imports_in_headless_core_and_cli(self):
        repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        files_to_check = [os.path.join(repo_root, "fbc_cli.py")]
        core_dir = os.path.join(repo_root, "core")
        for cur_dir, _subdirs, fnames in os.walk(core_dir):
            for fn in sorted(fnames):
                if not fn.endswith(".py"):
                    continue
                rel = os.path.relpath(os.path.join(cur_dir, fn), core_dir).replace(os.sep, "/")
                if rel in _QT_ONLY_CORE_MODULES:
                    continue
                files_to_check.append(os.path.join(cur_dir, fn))

        offenders = []
        for fp in files_to_check:
            with open(fp, encoding="utf-8") as fh:
                tree = ast.parse(fh.read(), filename=fp)
            # Проверяем только верхнеуровневые Import/ImportFrom вне try/except
            for node in tree.body:
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name.startswith("PyQt6"):
                            offenders.append(os.path.relpath(fp, repo_root))
                elif isinstance(node, ast.ImportFrom):
                    if (node.module or "").startswith("PyQt6"):
                        offenders.append(os.path.relpath(fp, repo_root))

        self.assertEqual(offenders, [], f"Unguarded top-level PyQt6 imports in headless modules: {offenders}")

    def test_fbc_cli_imports_in_subprocess_with_pyqt6_blocked(self):
        repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        code = (
            "import sys; sys.modules['PyQt6'] = None; sys.modules['PyQt6.QtCore'] = None; "
            "import fbc_cli, core.ai, core.i18n, core.watch_folder, core.lan_server; "
            "print(fbc_cli.__version__)"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            cwd=repo_root,
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, f"stderr: {proc.stderr}")
        self.assertEqual(proc.stdout.strip(), __version__)


class TestFbcCliCommands(unittest.TestCase):
    def test_version_flag(self):
        parser = fbc_cli.build_parser()
        buf = io.StringIO()
        with redirect_stdout(buf), self.assertRaises(SystemExit) as ctx:
            parser.parse_args(["--version"])
        self.assertEqual(ctx.exception.code, 0)
        self.assertIn(__version__, buf.getvalue())

    def test_ai_check_subcommand(self):
        with tempfile.TemporaryDirectory() as tmp:
            with (
                patch("fbc_cli.test_llm_connection", return_value=(True, "Ollama OK (1 model)")),
                patch("fbc_cli.test_image_connection", return_value=(True, "ComfyUI OK")),
            ):
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = fbc_cli.main(["--data-dir", tmp, "ai-check", "--target", "all"])
        self.assertEqual(rc, 0)
        out = buf.getvalue()
        self.assertIn("[OK] LLM: Ollama OK", out)
        self.assertIn("[OK] Image AI: ComfyUI OK", out)

    def test_convert_subcommand_invokes_converter(self):
        with tempfile.TemporaryDirectory() as tmp:
            fb2_path = os.path.join(tmp, "sample.fb2")
            with open(fb2_path, "w", encoding="utf-8") as fh:
                fh.write(
                    '<?xml version="1.0" encoding="utf-8"?>'
                    '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">'
                    "<description><title-info><book-title>CLI Test</book-title></title-info></description>"
                    "<body><section><p>Hello headless world.</p></section></body>"
                    "</FictionBook>"
                )
            fake_fbc = os.path.join(tmp, "fbc")
            with open(fake_fbc, "wb") as fh:
                fh.write(b"fake")
            out_dir = os.path.join(tmp, "out")
            expected_out = os.path.join(out_dir, "CLI Test.epub")

            with patch("fbc_cli.convert_book_file", return_value=[expected_out]) as mock_conv:
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = fbc_cli.main([
                        "--data-dir", tmp,
                        "--fbc", fake_fbc,
                        "convert", fb2_path,
                        "--to", "epub3",
                        "--out", out_dir,
                    ])
            self.assertEqual(rc, 0)
            mock_conv.assert_called_once()
            self.assertIn("[OK]", buf.getvalue())

    def test_watch_once_subcommand_with_no_rules(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_fbc = os.path.join(tmp, "fbc")
            with open(fake_fbc, "wb") as fh:
                fh.write(b"fake")
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = fbc_cli.main(["--data-dir", tmp, "--fbc", fake_fbc, "watch", "--once"])
            self.assertEqual(rc, 0)
            self.assertIn("Watch pass: rules=0", buf.getvalue())

    def test_load_cli_runtime_copies_config_yaml_to_base_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            rt = fbc_cli.load_cli_runtime(data_dir=tmp)
            expected_cfg = os.path.join(os.path.abspath(tmp), "config.yaml")
            self.assertEqual(rt["fbc_config"], expected_cfg)
            self.assertTrue(os.path.isfile(expected_cfg))

    def test_ai_check_all_skips_unconfigured_tts(self):
        with tempfile.TemporaryDirectory() as tmp:
            with (
                patch("fbc_cli.test_llm_connection", return_value=(True, "Ollama OK")),
                patch("fbc_cli.test_image_connection", return_value=(True, "ComfyUI OK")),
            ):
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = fbc_cli.main(["--data-dir", tmp, "ai-check", "--target", "all"])
            self.assertEqual(rc, 0)
            self.assertIn("[SKIP] TTS:", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
