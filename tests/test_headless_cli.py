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

    def test_serve_subcommand_starts_and_stops_cleanly(self):
        class _FakeServer:
            def __init__(self, **kwargs):
                self.kwargs = kwargs
                self.opds_enabled = kwargs.get("opds_enabled", True)
                self.started = False
                self.stopped = False

            def start(self, bind_host="0.0.0.0", port=0, fallback_random_port=False):
                self.started = True
                self.bind_host = bind_host
                self.port = port
                return port or 8787

            def build_base_url(self, host_ip):
                return f"http://{host_ip}:8787/"

            def build_opds_url(self, host_ip):
                return f"http://{host_ip}:8787/opds"

            def stop(self):
                self.stopped = True

        created_servers = []

        def _make_server(**kwargs):
            srv = _FakeServer(**kwargs)
            created_servers.append(srv)
            return srv

        def _immediate_cancel(cancel_event):
            cancel_event.set()

        with tempfile.TemporaryDirectory() as tmp:
            with (
                patch("core.lan_server.LanDeliveryServer", side_effect=_make_server),
                patch("core.lan_server.get_lan_ipv4_addresses", return_value=["192.168.1.50"]),
                patch("fbc_cli._install_signal_handlers", side_effect=_immediate_cancel),
            ):
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = fbc_cli.main([
                        "--data-dir", tmp,
                        "serve",
                        "--bind", "127.0.0.1",
                        "--port", "8899",
                        "--auth", "token",
                        "--token", "tok123",
                    ])
        self.assertEqual(rc, 0)
        self.assertEqual(len(created_servers), 1)
        srv = created_servers[0]
        self.assertTrue(srv.started)
        self.assertTrue(srv.stopped)
        self.assertEqual(srv.bind_host, "127.0.0.1")
        self.assertEqual(srv.port, 8899)
        self.assertEqual(srv.kwargs["auth_mode"], "token")
        self.assertIn("OPDS 1.2", buf.getvalue())

    def test_tts_subcommand_invokes_export_book_to_m4b(self):
        from types import SimpleNamespace

        with tempfile.TemporaryDirectory() as tmp:
            fb2_path = os.path.join(tmp, "story.fb2")
            with open(fb2_path, "w", encoding="utf-8") as fh:
                fh.write(
                    '<?xml version="1.0" encoding="utf-8"?>'
                    '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">'
                    "<description><title-info><book-title>TTS Story</book-title></title-info></description>"
                    "<body><section><title><p>Глава 1</p></title><p>Текст первой главы.</p></section></body>"
                    "</FictionBook>"
                )
            out_m4b = os.path.join(tmp, "story.m4b")
            fake_res = SimpleNamespace(
                output_path=out_m4b,
                chapters=[SimpleNamespace(title="Глава 1")],
                total_duration_ms=12345,
                has_cover=True,
            )
            with patch("core.ai.tts.export_book_to_m4b", return_value=fake_res) as mock_export:
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = fbc_cli.main([
                        "--data-dir", tmp,
                        "tts", fb2_path,
                        "--out", out_m4b,
                        "--engine", "edge_tts",
                        "--chapters", "1",
                    ])
        self.assertEqual(rc, 0)
        mock_export.assert_called_once()
        kwargs = mock_export.call_args.kwargs
        self.assertEqual(kwargs["engine"], "edge_tts")
        self.assertEqual(kwargs["chapter_indices"], [1])
        self.assertIn("Audiobook saved:", buf.getvalue())

    def test_xray_subcommand_exports_fb2_and_kindle_sidecar(self):
        from types import SimpleNamespace

        with tempfile.TemporaryDirectory() as tmp:
            fb2_path = os.path.join(tmp, "novel.fb2")
            with open(fb2_path, "w", encoding="utf-8") as fh:
                fh.write(
                    '<?xml version="1.0" encoding="utf-8"?>'
                    '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">'
                    "<description><title-info><book-title>XRay Novel</book-title></title-info></description>"
                    "<body><section><p>Андрей Болконский и Пьер Безухов.</p></section></body>"
                    "</FictionBook>"
                )
            out_fb2 = os.path.join(tmp, "novel_xray.fb2")
            out_asc = os.path.join(tmp, "XRAY.entities.FBCXRAY001.asc")
            fake_glossary = SimpleNamespace(entities=[SimpleNamespace(name="Пьер")], chapters_analyzed=1, used_llm=False)
            fake_ww = SimpleNamespace(hints=[SimpleNamespace(word="эполеты")], source_lang="ru")
            with (
                patch("core.ai.xray.generate_xray_glossary", return_value=fake_glossary) as mock_gl,
                patch("core.ai.xray.generate_wordwise_hints", return_value=fake_ww) as mock_ww,
                patch("core.ai.xray.export_kindle_xray_sqlite", return_value=out_asc) as mock_asc,
                patch("core.ai.xray.inject_xray_and_wordwise_into_fb2", return_value=b"<FictionBook/>") as mock_inj,
            ):
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = fbc_cli.main([
                        "--data-dir", tmp,
                        "xray", fb2_path,
                        "--no-llm",
                        "--wordwise",
                        "--out-fb2", out_fb2,
                        "--kindle-asc", out_asc,
                    ])
            self.assertEqual(rc, 0)
            mock_gl.assert_called_once()
            mock_ww.assert_called_once()
            mock_asc.assert_called_once()
            mock_inj.assert_called_once()
            self.assertTrue(os.path.isfile(out_fb2))
            out = buf.getvalue()
            self.assertIn("X-Ray: 1 entries", out)
            self.assertIn("Word Wise: 1 rare word(s)", out)
            self.assertIn("FB2 with glossary saved:", out)


if __name__ == "__main__":
    unittest.main()
