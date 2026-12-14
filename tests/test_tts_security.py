"""Регрессионные тесты безопасности TTS CLI и проверки SHA-256 моделей Piper (F-16, F-24)."""

from __future__ import annotations

import hashlib
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core.ai import tts_engines, tts_installer


class TestTtsCliSecurity(unittest.TestCase):
    """F-16: отклонение ведущего '-', передача текста через --file и .resolve() модели."""

    def test_validate_cli_voice_name_rejects_leading_dash_and_control_chars(self) -> None:
        self.assertEqual(tts_engines._validate_cli_voice_name("ru-RU-DmitryNeural"), "ru-RU-DmitryNeural")
        self.assertEqual(tts_engines._validate_cli_voice_name(""), "")
        for bad in ("-v", "--rate=100", " -flag", "voice\x00bad", "voice\nbad", "voice\rbad"):
            with self.assertRaises(tts_engines.TtsError):
                tts_engines._validate_cli_voice_name(bad)

    def test_edge_tts_uses_temp_file_and_cleans_up(self) -> None:
        captured_cmd: list[str] = []
        captured_file_content: list[str] = []

        def fake_run(cmd, *, cancel_event=None, timeout=60.0, stdin_bytes=None):
            captured_cmd.extend(cmd)
            file_idx = cmd.index("--file")
            txt_path = cmd[file_idx + 1]
            self.assertTrue(os.path.isfile(txt_path))
            with open(txt_path, encoding="utf-8") as fh:
                captured_file_content.append(fh.read())
            media_idx = cmd.index("--write-media")
            with open(cmd[media_idx + 1], "wb") as out:
                out.write(b"ID3dummy")
            return subprocess.CompletedProcess(cmd, 0, b"", b"")

        with tempfile.TemporaryDirectory() as tmp:
            with (
                patch("core.ai.tts._find_binary", return_value="/usr/bin/edge-tts"),
                patch("core.ai.tts._run_subprocess_cancellable", side_effect=fake_run),
                patch.object(tts_engines, "_find_binary", return_value="/usr/bin/edge-tts"),
                patch.object(tts_engines, "_run_subprocess_cancellable", side_effect=fake_run),
            ):
                tts_engines.synthesize_text_chunk(
                    "--dangerous-leading-dash text",
                    Path(tmp),
                    "chunk_001",
                    engine="edge_tts",
                    voice="ru-RU-DmitryNeural",
                )

            self.assertIn("--file", captured_cmd)
            self.assertNotIn("--text", captured_cmd)
            self.assertEqual(captured_file_content, ["--dangerous-leading-dash text"])
            txt_path = captured_cmd[captured_cmd.index("--file") + 1]
            self.assertFalse(os.path.exists(txt_path))

    def test_edge_tts_rejects_leading_dash_voice(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with (
                patch("core.ai.tts._find_binary", return_value="/usr/bin/edge-tts"),
                patch.object(tts_engines, "_find_binary", return_value="/usr/bin/edge-tts"),
            ):
                with self.assertRaises(tts_engines.TtsError):
                    tts_engines.synthesize_text_chunk(
                        "Hello",
                        Path(tmp),
                        "chunk_001",
                        engine="edge_tts",
                        voice="--inject",
                    )

    def test_piper_resolves_model_path(self) -> None:
        captured_cmd: list[str] = []

        def fake_run(cmd, *, cancel_event=None, timeout=60.0, stdin_bytes=None):
            captured_cmd.extend(cmd)
            out_idx = cmd.index("--output_file")
            with open(cmd[out_idx + 1], "wb") as out:
                out.write(b"RIFFdummy")
            return subprocess.CompletedProcess(cmd, 0, b"", b"")

        with tempfile.TemporaryDirectory() as tmp:
            model_path = os.path.join(tmp, "-weird-model.onnx")
            with open(model_path, "wb") as fh:
                fh.write(b"onnx")
            with (
                patch("core.ai.tts._find_binary", return_value="/usr/bin/piper"),
                patch("core.ai.tts._run_subprocess_cancellable", side_effect=fake_run),
                patch.object(tts_engines, "_find_binary", return_value="/usr/bin/piper"),
                patch.object(tts_engines, "_run_subprocess_cancellable", side_effect=fake_run),
            ):
                tts_engines.synthesize_text_chunk(
                    "Привет",
                    Path(tmp),
                    "chunk_001",
                    engine="piper",
                    model=model_path,
                )

            m_idx = captured_cmd.index("--model")
            self.assertTrue(os.path.isabs(captured_cmd[m_idx + 1]))
            self.assertFalse(captured_cmd[m_idx + 1].startswith("-"))


class TestPiperSha256Verification(unittest.TestCase):
    """F-24: проверка SHA-256 для .onnx и .onnx.json (строгая при явном хэше, fallback с warning для каталога)."""

    def _fake_download_factory(self, onnx_bytes: bytes, cfg_bytes: bytes):
        class _FakeResp:
            def __init__(self, payload: bytes):
                self._payload = payload
                self._pos = 0
                self.headers = {"Content-Length": str(len(payload))}

            def read(self, n: int = -1) -> bytes:
                if self._pos >= len(self._payload):
                    return b""
                if n < 0:
                    chunk = self._payload[self._pos :]
                    self._pos = len(self._payload)
                    return chunk
                chunk = self._payload[self._pos : self._pos + n]
                self._pos += len(chunk)
                return chunk

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def fake_urlopen(req, **_kwargs):
            url = req.full_url if hasattr(req, "full_url") else str(req)
            if url.endswith(".onnx.json"):
                return _FakeResp(cfg_bytes)
            return _FakeResp(onnx_bytes)

        return fake_urlopen

    def test_explicit_onnx_and_config_sha256_mismatch_raises(self) -> None:
        onnx_data = b"onnx-binary-data"
        cfg_data = b'{"sample_rate": 22050}'
        onnx_sha = hashlib.sha256(onnx_data).hexdigest()
        spec = tts_installer.PiperVoiceSpec(
            voice_id="test_voice",
            name="Test Voice",
            lang="ru",
            quality="medium",
            size_mb=1,
            onnx_rel_path="ru/ru_RU/test/medium/test_voice.onnx",
            config_rel_path="ru/ru_RU/test/medium/test_voice.onnx.json",
            sha256="",
            config_sha256="",
        )
        with tempfile.TemporaryDirectory() as tmp:
            fake_open = self._fake_download_factory(onnx_data, cfg_data)
            with patch.object(tts_installer, "safe_urlopen", side_effect=fake_open):
                with self.assertRaises(tts_installer.TtsInstallerError):
                    tts_installer.download_piper_voice(
                        spec,
                        tmp,
                        expected_sha256="0" * 64,
                    )
                with self.assertRaises(tts_installer.TtsInstallerError):
                    tts_installer.download_piper_voice(
                        spec,
                        tmp,
                        expected_sha256=onnx_sha,
                        expected_config_sha256="f" * 64,
                    )

    def test_catalog_sha256_mismatch_logs_warning_and_falls_back(self) -> None:
        onnx_data = b"onnx-binary-data"
        cfg_data = b'{"sample_rate": 22050}'
        spec = tts_installer.PiperVoiceSpec(
            voice_id="test_voice_fallback",
            name="Test Voice Fallback",
            lang="ru",
            quality="medium",
            size_mb=1,
            onnx_rel_path="ru/ru_RU/test/medium/test_voice_fallback.onnx",
            config_rel_path="ru/ru_RU/test/medium/test_voice_fallback.onnx.json",
            sha256="a" * 64,
            config_sha256="b" * 64,
        )
        with tempfile.TemporaryDirectory() as tmp:
            fake_open = self._fake_download_factory(onnx_data, cfg_data)
            with (
                patch.object(tts_installer, "safe_urlopen", side_effect=fake_open),
                self.assertLogs("fbc_gui.ai_tts_installer", level="WARNING") as cm,
            ):
                installed = tts_installer.download_piper_voice(spec, tmp)
            self.assertTrue(os.path.isfile(installed.onnx_path))
            self.assertTrue(os.path.isfile(installed.config_path))
            self.assertTrue(any("SHA-256" in msg for msg in cm.output))


if __name__ == "__main__":
    unittest.main()
