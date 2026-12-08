"""Unit tests for native Ollama TTS engine, Ollama model discovery/pull, and UI controls."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from core.ai.capabilities import get_tts_status
from core.ai.client import (
    OLLAMA_RECOMMENDED_LLM_MODELS,
    OLLAMA_RECOMMENDED_TTS_MODELS,
    fetch_ollama_model_info,
    fetch_ollama_models,
    pull_ollama_model,
)
from core.ai.http import AiCancelledError, AiHttpError
from core.ai.tts import (
    DEFAULT_TTS_MODELS,
    DEFAULT_TTS_URLS,
    DEFAULT_TTS_VOICES,
    TTS_ENGINES,
    _build_atempo_filter,
    export_book_to_m4b,
    fetch_tts_voices,
    make_silence_wav,
    synthesize_text_chunk,
    test_tts_connection,
)
from core.config import get_default_app_settings


class TestOllamaModelsAndPull(unittest.TestCase):
    def test_fetch_ollama_models_all_and_speech_only(self):
        tags_resp = {
            "models": [
                {"name": "qwen2.5:7b"},
                {"name": "phonon:latest"},
                {"name": "lfm3-audio:latest"},
            ]
        }
        show_map = {
            "qwen2.5:7b": {"capabilities": ["completion"]},
            "phonon:latest": {"capabilities": ["speech"], "voices": ["default", "Zoey", "Easton"]},
            "lfm3-audio:latest": {"capabilities": ["speech"], "voices": [{"name": "default"}]},
        }

        def _fake_json(url, **kwargs):
            if url.endswith("/api/tags"):
                return tags_resp
            if url.endswith("/api/show"):
                model = (kwargs.get("payload") or {}).get("model")
                return show_map[model]
            raise AssertionError(f"Unexpected URL: {url}")

        with mock.patch("core.ai.client.ai_http_json", side_effect=_fake_json):
            all_models, note_all = fetch_ollama_models({"ai_allow_local_endpoints": "true"})
            self.assertEqual(all_models, ["qwen2.5:7b", "phonon:latest", "lfm3-audio:latest"])
            self.assertIn("3 installed", note_all)

            speech_models, note_sp = fetch_ollama_models(
                {"ai_allow_local_endpoints": "true"},
                speech_only=True,
            )
            self.assertEqual(speech_models, ["phonon:latest", "lfm3-audio:latest"])
            self.assertIn("2 speech", note_sp)

            info = fetch_ollama_model_info({"ai_allow_local_endpoints": "true"}, "phonon:latest")
            self.assertEqual(info["capabilities"], ["speech"])
            self.assertEqual(info["voices"], ["default", "Zoey", "Easton"])

    def test_pull_ollama_model_streams_progress_and_handles_cancel(self):
        events_seen: list[tuple[str, int, int]] = []

        def _fake_ndjson(url, *, on_event=None, cancel_event=None, **kwargs):
            self.assertTrue(url.endswith("/api/pull"))
            self.assertEqual(kwargs.get("payload"), {"model": "phonon", "stream": True})
            stream = [
                {"status": "pulling manifest"},
                {"status": "downloading", "completed": 1024, "total": 4096},
                {"status": "downloading", "completed": 4096, "total": 4096},
                {"status": "success"},
            ]
            for evt in stream:
                if cancel_event is not None and cancel_event.is_set():
                    raise AiCancelledError("cancelled")
                if on_event is not None:
                    on_event(evt)
            return stream

        with mock.patch("core.ai.client.ai_http_ndjson_stream", side_effect=_fake_ndjson):
            st = pull_ollama_model(
                {"ai_allow_local_endpoints": "true"},
                "phonon",
                progress_cb=lambda s, done, tot: events_seen.append((s, done, tot)),
            )
            self.assertEqual(st, "success")
            self.assertEqual(len(events_seen), 4)
            self.assertEqual(events_seen[1], ("downloading", 1024, 4096))

            ev = threading.Event()
            ev.set()
            with self.assertRaises(AiCancelledError):
                pull_ollama_model({"ai_allow_local_endpoints": "true"}, "phonon", cancel_event=ev)

    def test_pull_ollama_model_rejects_empty_name(self):
        with self.assertRaises(AiHttpError):
            pull_ollama_model({}, "   ")


class TestOllamaTtsBackend(unittest.TestCase):
    def test_ollama_tts_registered_with_expected_defaults(self):
        self.assertIn("ollama_tts", TTS_ENGINES)
        self.assertEqual(DEFAULT_TTS_URLS["ollama_tts"], "http://localhost:11434")
        self.assertEqual(DEFAULT_TTS_MODELS["ollama_tts"], "phonon")
        self.assertEqual(DEFAULT_TTS_VOICES["ollama_tts"], "default")

    def test_synthesize_text_chunk_sends_strictly_minimal_payload(self):
        captured: dict = {}

        def _fake_http_bytes(url, *, method="GET", data=None, headers=None, **kwargs):
            captured["url"] = url
            captured["method"] = method
            captured["payload"] = json.loads(data.decode("utf-8"))
            return 200, {"content-type": "audio/wav"}, b"RIFFfakewavdata"

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch("core.ai.tts.ai_http_bytes", side_effect=_fake_http_bytes):
                out = synthesize_text_chunk(
                    "Hello world.",
                    Path(tmp),
                    "chunk_001",
                    engine="ollama_tts",
                    app_settings={"ai_tts_base_url": "http://localhost:11434", "ai_allow_local_endpoints": "true"},
                    voice="Zoey",
                    model="phonon",
                    speed=1.35,
                    lang="en",
                    instruct="should not be sent",
                )
            self.assertEqual(out.suffix, ".wav")
            self.assertTrue(out.is_file())
            self.assertEqual(captured["url"], "http://localhost:11434/v1/audio/speech")
            self.assertEqual(captured["method"], "POST")
            # Strictly minimal payload: no speed, instructions, language, or ref_audio
            self.assertEqual(
                captured["payload"],
                {
                    "model": "phonon",
                    "input": "Hello world.",
                    "voice": "Zoey",
                    "response_format": "wav",
                },
            )

    def test_atempo_filter_helper(self):
        self.assertEqual(_build_atempo_filter(1.0), "")
        self.assertEqual(_build_atempo_filter(1.005), "")
        self.assertEqual(_build_atempo_filter(1.25), "atempo=1.250")
        self.assertEqual(_build_atempo_filter(0.8), "atempo=0.800")
        # Clamped to valid [0.5, 2.0]
        self.assertEqual(_build_atempo_filter(3.5), "atempo=2.000")
        self.assertEqual(_build_atempo_filter(0.2), "atempo=0.500")

    def test_export_book_to_m4b_applies_atempo_for_ollama_tts(self):
        sample_fb2 = (
            b'<?xml version="1.0" encoding="utf-8"?>'
            b"<FictionBook><description><title-info>"
            b"<book-title>Test Book</book-title><lang>en</lang>"
            b"</title-info></description>"
            b"<body><section><title><p>Chapter 1</p></title>"
            b"<p>Short test sentence for Ollama speech.</p></section></body></FictionBook>"
        )
        ffmpeg_cmds: list[list[str]] = []

        def _fake_synth(text, out_dir, stem, **kwargs):
            return make_silence_wav(Path(out_dir) / f"{stem}.wav", duration_ms=500)

        def _fake_subproc(cmd, **kwargs):
            ffmpeg_cmds.append(list(cmd))
            out_file = Path(cmd[-1])
            if out_file.suffix == ".wav":
                make_silence_wav(out_file, duration_ms=400)
            else:
                out_file.write_bytes(b"fake-m4b-data")
            return subprocess.CompletedProcess(cmd, 0, b"", b"")

        with tempfile.TemporaryDirectory() as tmp:
            out_m4b = Path(tmp) / "out.m4b"
            with (
                mock.patch("core.ai.tts.find_ffmpeg_binary", return_value="/usr/bin/ffmpeg"),
                mock.patch("core.ai.tts.find_ffprobe_binary", return_value=""),
                mock.patch("core.ai.tts.synthesize_text_chunk", side_effect=_fake_synth),
                mock.patch("core.ai.tts._run_subprocess_cancellable", side_effect=_fake_subproc),
            ):
                res = export_book_to_m4b(
                    sample_fb2,
                    out_m4b,
                    {"ai_tts_engine": "ollama_tts", "ai_tts_loudnorm": "false"},
                    engine="ollama_tts",
                    speed=1.25,
                    use_cover_studio_if_missing=False,
                    resume=False,
                )
            self.assertTrue(res.output_path.is_file())
            # First ffmpeg invocation merges/normalizes the chapter WAV with atempo=1.250
            self.assertGreaterEqual(len(ffmpeg_cmds), 2)
            self.assertIn("-af", ffmpeg_cmds[0])
            af_idx = ffmpeg_cmds[0].index("-af")
            self.assertEqual(ffmpeg_cmds[0][af_idx + 1], "atempo=1.250")

    def test_fetch_tts_voices_and_test_connection_for_ollama_tts(self):
        cfg = {
            "ai_tts_engine": "ollama_tts",
            "ai_tts_base_url": "http://localhost:11434",
            "ai_tts_model": "phonon",
            "ai_allow_local_endpoints": "true",
        }
        with mock.patch(
            "core.ai.tts.fetch_ollama_model_info",
            return_value={"model": "phonon", "capabilities": ["speech"], "voices": ["default", "Zoey"], "raw": {}},
        ):
            voices, note = fetch_tts_voices(cfg)
            self.assertEqual(voices, ["default", "Zoey"])
            self.assertIn("phonon", note)

        with (
            mock.patch("core.ai.tts.find_ffmpeg_binary", return_value="/usr/bin/ffmpeg"),
            mock.patch("core.ai.tts.fetch_ollama_models", return_value=(["qwen2.5:7b"], "1 model")),
        ):
            ok, msg = test_tts_connection(cfg)
            self.assertFalse(ok)
            self.assertIn("not installed", msg)

        with (
            mock.patch("core.ai.tts.find_ffmpeg_binary", return_value="/usr/bin/ffmpeg"),
            mock.patch("core.ai.tts.fetch_ollama_models", return_value=(["phonon:latest"], "1 model")),
            mock.patch(
                "core.ai.tts.fetch_ollama_model_info",
                return_value={"model": "phonon", "capabilities": ["speech"], "voices": ["default", "Zoey"], "raw": {}},
            ),
        ):
            ok, msg = test_tts_connection(cfg)
            self.assertTrue(ok)
            self.assertIn("Ollama TTS OK", msg)

    def test_capabilities_status_for_ollama_tts(self):
        cfg = get_default_app_settings()
        cfg["ai_enabled"] = "true"
        cfg["ai_tts_enabled"] = "true"
        cfg["ai_tts_engine"] = "ollama_tts"
        cfg["ai_tts_base_url"] = "http://localhost:11434"
        cfg["ai_allow_local_endpoints"] = "true"
        self.assertTrue(get_tts_status(cfg).ready)

        cfg["ai_allow_local_endpoints"] = "false"
        st = get_tts_status(cfg)
        self.assertFalse(st.ready)
        self.assertEqual(st.reason_code, "local_disabled")


class TestOllamaPullUiSmoke(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication

        cls._app = QApplication.instance() or QApplication([])

    def test_ollama_pull_dialog_presets_llm_and_tts(self):
        from ui.dialogs.ollama_pull_dialog import OllamaPullDialog

        dlg_llm = OllamaPullDialog(None, {}, mode="llm", initial_model="qwen2.5:7b")
        try:
            items = [dlg_llm.model_combo.itemText(i) for i in range(dlg_llm.model_combo.count())]
            self.assertEqual(tuple(items), OLLAMA_RECOMMENDED_LLM_MODELS)
            self.assertEqual(dlg_llm.model_combo.currentText(), "qwen2.5:7b")
        finally:
            dlg_llm.close()
            dlg_llm.deleteLater()

        dlg_tts = OllamaPullDialog(None, {}, mode="tts", initial_model="lfm3-audio")
        try:
            items = [dlg_tts.model_combo.itemText(i) for i in range(dlg_tts.model_combo.count())]
            self.assertEqual(tuple(items), OLLAMA_RECOMMENDED_TTS_MODELS)
            self.assertEqual(dlg_tts.model_combo.currentText(), "lfm3-audio")
        finally:
            dlg_tts.close()
            dlg_tts.deleteLater()


if __name__ == "__main__":
    unittest.main()
