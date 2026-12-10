"""Tests for Stage 4: Local TTS -> M4B audiobook exporter, FFMETADATA1, Cover Studio fallback, and CLI."""

from __future__ import annotations

import io
import subprocess
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from core.ai.tts import (
    TtsError,
    build_ffmetadata,
    export_book_to_m4b,
    measure_audio_duration_ms,
    parse_chapter_selection,
    split_text_for_tts,
    synthesize_text_chunk,
    test_tts_connection,
)
from fbc_cli import main as cli_main

SAMPLE_FB2_AUDIO = """<?xml version="1.0" encoding="utf-8"?>
<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">
  <description>
    <title-info>
      <author><first-name>Иван</first-name><last-name>Петров</last-name></author>
      <book-title>Путь к Северу</book-title>
      <sequence name="Северный цикл" number="1"/>
      <genre>sf_fantasy</genre>
      <lang>ru</lang>
    </title-info>
  </description>
  <body>
    <section>
      <title><p>Глава 1. Отправление</p></title>
      <p>Утро выдалось холодным и ясным. Корабль поднял паруса и вышел из гавани.</p>
    </section>
    <section>
      <title><p>Глава 2. Шторм</p></title>
      <p>К полудню ветер усилился, но команда уверенно держала курс на север.</p>
    </section>
  </body>
</FictionBook>
""".encode()


def _make_wav_bytes(duration_ms: int = 500, sample_rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    n_frames = max(1, int(sample_rate * (duration_ms / 1000.0)))
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(b"\x00\x00" * n_frames)
    return buf.getvalue()


class TestTtsAudiobook(unittest.TestCase):
    def test_split_text_for_tts_respects_sentence_boundaries(self):
        text = "First sentence. Second sentence! Third sentence?\n\nFourth paragraph is here."
        chunks = split_text_for_tts(text, max_chars=120)
        self.assertGreaterEqual(len(chunks), 1)
        joined = " ".join(chunks)
        for token in ("First", "Second", "Third", "Fourth"):
            self.assertIn(token, joined)

    def test_parse_chapter_selection(self):
        self.assertEqual(parse_chapter_selection("", 4), [1, 2, 3, 4])
        self.assertEqual(parse_chapter_selection("1,3-4", 5), [1, 3, 4])
        self.assertEqual(parse_chapter_selection("4-2", 5), [2, 3, 4])
        with self.assertRaises(TtsError):
            parse_chapter_selection("abc", 3)

    def test_build_ffmetadata_escapes_special_chars_and_chapters(self):
        meta = {
            "first": "Иван",
            "last": "Петров",
            "title": "Путь=1; #2",
            "series": "Северный цикл",
            "genres": ["sf_fantasy"],
        }
        ff = build_ffmetadata(meta, [("Глава 1=Начало", 0, 1500), ("Глава 2; Финал", 1500, 3200)])
        self.assertTrue(ff.startswith(";FFMETADATA1\n"))
        self.assertIn("title=Путь\\=1\\; \\#2", ff)
        self.assertIn("artist=Иван Петров", ff)
        self.assertIn("media_type=2", ff)
        self.assertIn("START=0", ff)
        self.assertIn("END=1500", ff)
        self.assertIn("title=Глава 1\\=Начало", ff)
        self.assertIn("title=Глава 2\\; Финал", ff)

    def test_measure_audio_duration_ms_native_wav(self):
        with tempfile.TemporaryDirectory() as tmp:
            wav_fp = Path(tmp) / "sample.wav"
            wav_fp.write_bytes(_make_wav_bytes(duration_ms=750))
            ms = measure_audio_duration_ms(wav_fp, ffprobe_bin="")
            self.assertEqual(ms, 750)

    def test_synthesize_kokoro_and_silero_via_http(self):
        wav_data = _make_wav_bytes(300)
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            with patch("core.ai.tts.ai_http_bytes", return_value=(200, {"content-type": "audio/wav"}, wav_data)) as mock_http:
                p1 = synthesize_text_chunk(
                    "Hello world.",
                    out_dir,
                    "c1",
                    engine="kokoro",
                    app_settings={"ai_allow_local_endpoints": "true"},
                    voice="af_heart",
                )
                self.assertEqual(p1.suffix, ".wav")
                self.assertTrue(p1.is_file())
                self.assertIn("/v1/audio/speech", mock_http.call_args[0][0])

                p2 = synthesize_text_chunk(
                    "Привет мир.",
                    out_dir,
                    "c2",
                    engine="silero",
                    app_settings={"ai_allow_local_endpoints": "true"},
                    voice="aidar",
                )
                self.assertEqual(p2.suffix, ".wav")
                self.assertTrue(p2.is_file())
                self.assertIn("/tts", mock_http.call_args[0][0])

    def test_test_tts_connection_kokoro_and_ffmpeg(self):
        with (
            patch("core.ai.tts.find_ffmpeg_binary", return_value="/usr/local/bin/ffmpeg"),
            patch("core.ai.tts.ai_http_bytes", return_value=(200, {}, b"{}")),
        ):
            ok, msg = test_tts_connection({"ai_tts_engine": "kokoro", "ai_allow_local_endpoints": "true"})
            self.assertTrue(ok)
            self.assertIn("Kokoro TTS OK", msg)

        with (
            patch("core.ai.tts.find_ffmpeg_binary", return_value=""),
            patch("core.ai.tts.ai_http_bytes", return_value=(200, {}, b"{}")),
        ):
            ok, msg = test_tts_connection({"ai_tts_engine": "kokoro", "ai_allow_local_endpoints": "true"})
            self.assertFalse(ok)
            self.assertIn("NOT FOUND", msg)

    def test_export_book_to_m4b_with_cover_studio_and_chapters(self):
        wav_data = _make_wav_bytes(600)
        recorded_cmds: list[list[str]] = []

        def _fake_subproc(cmd, **_kwargs):
            recorded_cmds.append(list(cmd))
            # Write fake M4B bytes to the last argument (output file)
            Path(cmd[-1]).write_bytes(b"FAKE_M4B_DATA")
            return subprocess.CompletedProcess(cmd, 0, b"", b"")

        with tempfile.TemporaryDirectory() as tmp:
            out_m4b = Path(tmp) / "north.m4b"
            with (
                patch("core.ai.tts.find_ffmpeg_binary", return_value="/usr/bin/ffmpeg"),
                patch("core.ai.tts.find_ffprobe_binary", return_value=""),
                patch("core.ai.tts.ai_http_bytes", return_value=(200, {"content-type": "audio/wav"}, wav_data)),
                patch("core.ai.tts._run_subprocess_cancellable", side_effect=_fake_subproc),
            ):
                res = export_book_to_m4b(
                    SAMPLE_FB2_AUDIO,
                    out_m4b,
                    app_settings={"ai_tts_engine": "kokoro", "ai_allow_local_endpoints": "true"},
                    use_cover_studio_if_missing=True,
                )
            self.assertEqual(res.output_path, out_m4b)
            self.assertTrue(out_m4b.is_file())
            self.assertEqual(len(res.chapters), 2)
            self.assertEqual(res.chapters[0].start_ms, 0)
            self.assertEqual(res.chapters[0].end_ms, 600)
            self.assertEqual(res.chapters[1].start_ms, 600)
            self.assertEqual(res.chapters[1].end_ms, 1200)
            self.assertEqual(res.total_duration_ms, 1200)
            self.assertTrue(res.has_cover)
            self.assertTrue(res.used_cover_studio)
            # Final ffmpeg command must include attached_pic cover and map_chapters
            final_cmd = recorded_cmds[-1]
            self.assertIn("attached_pic", final_cmd)
            self.assertIn("-map_chapters", final_cmd)

    def test_cli_tts_subcommand_end_to_end(self):
        wav_data = _make_wav_bytes(400)

        def _fake_subproc(cmd, **_kwargs):
            Path(cmd[-1]).write_bytes(b"FAKE_M4B_CLI")
            return subprocess.CompletedProcess(cmd, 0, b"", b"")

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            in_fb2 = tmp_dir / "book.fb2"
            in_fb2.write_bytes(SAMPLE_FB2_AUDIO)
            out_m4b = tmp_dir / "book.m4b"
            with (
                patch("core.ai.tts.find_ffmpeg_binary", return_value="/usr/bin/ffmpeg"),
                patch("core.ai.tts.find_ffprobe_binary", return_value=""),
                patch("core.ai.tts.ai_http_bytes", return_value=(200, {"content-type": "audio/wav"}, wav_data)),
                patch("core.ai.tts._run_subprocess_cancellable", side_effect=_fake_subproc),
            ):
                rc = cli_main([
                    "--data-dir",
                    str(tmp_dir / "cfg"),
                    "tts",
                    str(in_fb2),
                    "--out",
                    str(out_m4b),
                    "--engine",
                    "kokoro",
                    "--chapters",
                    "1",
                ])
            self.assertEqual(rc, 0)
            self.assertTrue(out_m4b.is_file())

    def test_openai_compat_presets_qwen3_chatterbox_xtts(self):
        import json

        from core.ai.tts import DEFAULT_TTS_CHUNK_CHARS

        self.assertLess(DEFAULT_TTS_CHUNK_CHARS["chatterbox"], DEFAULT_TTS_CHUNK_CHARS["kokoro"])
        self.assertLess(DEFAULT_TTS_CHUNK_CHARS["qwen3_tts"], DEFAULT_TTS_CHUNK_CHARS["kokoro"])
        self.assertLess(DEFAULT_TTS_CHUNK_CHARS["xtts_v2"], DEFAULT_TTS_CHUNK_CHARS["kokoro"])

        wav_data = _make_wav_bytes(250)
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            for eng, exp_port, exp_model in (
                ("qwen3_tts", ":8880", "qwen3-tts"),
                ("chatterbox", ":8004", "chatterbox"),
                ("xtts_v2", ":8000", "tts-1-hd"),
            ):
                with patch("core.ai.tts.ai_http_bytes", return_value=(200, {"content-type": "audio/wav"}, wav_data)) as m:
                    p = synthesize_text_chunk(
                        "Проверка русской речи.",
                        out_dir,
                        f"c_{eng}",
                        engine=eng,
                        app_settings={"ai_allow_local_endpoints": "true"},
                        lang="ru",
                    )
                    self.assertTrue(p.is_file())
                    url_called = m.call_args[0][0]
                    self.assertIn(exp_port, url_called)
                    self.assertTrue(url_called.endswith("/v1/audio/speech"))
                    body = json.loads(m.call_args[1]["data"].decode("utf-8"))
                    self.assertEqual(body["model"], exp_model)
                    self.assertEqual(body["language"], "ru")

        with (
            patch("core.ai.tts.find_ffmpeg_binary", return_value="/usr/bin/ffmpeg"),
            patch("core.ai.tts.ai_http_bytes", return_value=(200, {}, b'[{"name":"Ivan"}]')),
        ):
            ok, msg = test_tts_connection({"ai_tts_engine": "chatterbox", "ai_allow_local_endpoints": "true"})
            self.assertTrue(ok)
            self.assertIn("Chatterbox TTS OK", msg)

    def test_fetch_tts_voices_endpoints(self):
        from core.ai.tts import fetch_tts_voices

        with patch(
            "core.ai.tts.ai_http_bytes",
            return_value=(200, {}, b'{"voices": ["Ryan", "Serena", "clone:Narrator"]}'),
        ):
            voices, note = fetch_tts_voices({"ai_tts_engine": "qwen3_tts", "ai_allow_local_endpoints": "true"})
            self.assertEqual(voices, ["Ryan", "Serena", "clone:Narrator"])
            self.assertIn("3 voice(s)", note)

        with patch(
            "core.ai.tts.ai_http_bytes",
            return_value=(200, {}, b'[{"display_name": "Elena", "filename": "elena.wav"}]'),
        ):
            voices, _note = fetch_tts_voices({"ai_tts_engine": "chatterbox", "ai_allow_local_endpoints": "true"})
            self.assertEqual(voices, ["Elena"])

        voices, _note = fetch_tts_voices({"ai_tts_engine": "edge_tts"})
        self.assertIn("ru-RU-DmitryNeural", voices)

    def test_normalize_russian_text_for_tts(self):
        from core.ai.tts import normalize_russian_text_for_tts

        raw = "Глава XIV.\n* * *\nВ XIX в. и в 1984 г. жили люди и т. д., т. е. напр. см. стр. 12. I am fine."
        out = normalize_russian_text_for_tts(raw, apply_ruaccent=False)
        self.assertIn("Глава 14.", out)
        self.assertNotIn("* * *", out)
        self.assertIn("19 века", out)
        self.assertIn("1984 года", out)
        self.assertIn("и так далее", out)
        self.assertIn("то есть", out)
        self.assertIn("например", out)
        self.assertIn("смотри", out)
        self.assertIn("страница 12", out)
        self.assertIn("I am fine.", out)

    def test_loudnorm_flag_and_fallback_in_m4b_export(self):
        wav_data = _make_wav_bytes(500)
        recorded_cmds: list[list[str]] = []

        def _fake_subproc_fallback(cmd, **_kwargs):
            recorded_cmds.append(list(cmd))
            if "-af" in cmd:
                return subprocess.CompletedProcess(cmd, 1, b"", b"No such filter: loudnorm")
            Path(cmd[-1]).write_bytes(b"FAKE_M4B_OK")
            return subprocess.CompletedProcess(cmd, 0, b"", b"")

        with tempfile.TemporaryDirectory() as tmp:
            out_m4b = Path(tmp) / "norm.m4b"
            with (
                patch("core.ai.tts.find_ffmpeg_binary", return_value="/usr/bin/ffmpeg"),
                patch("core.ai.tts.find_ffprobe_binary", return_value=""),
                patch("core.ai.tts.ai_http_bytes", return_value=(200, {"content-type": "audio/wav"}, wav_data)),
                patch("core.ai.tts._run_subprocess_cancellable", side_effect=_fake_subproc_fallback),
            ):
                res = export_book_to_m4b(
                    SAMPLE_FB2_AUDIO,
                    out_m4b,
                    app_settings={"ai_tts_engine": "qwen3_tts", "ai_allow_local_endpoints": "true"},
                    chapter_indices=[1],
                    loudnorm=True,
                )
            self.assertTrue(out_m4b.is_file())
            self.assertEqual(res.engine, "qwen3_tts")
            self.assertTrue(any("-af" in c for c in recorded_cmds))
            self.assertNotIn("-af", recorded_cmds[-1])

    def test_voice_profiles_crud_and_cloning_payloads(self):
        import json

        from core.ai.tts_voices import (
            delete_voice_profile,
            list_voice_profiles,
            load_voice_profile,
            save_voice_profile,
            update_voice_profile_meta,
        )

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            voices_dir = tmp_dir / "clones"
            src_wav = tmp_dir / "narrator.wav"
            src_wav.write_bytes(_make_wav_bytes(duration_ms=1000, sample_rate=24000))

            prof = save_voice_profile(voices_dir, "Диктор Иван", src_wav, ref_text="Пример речи.", lang="ru")
            self.assertTrue(prof.wav_path.is_file())
            self.assertEqual(prof.ref_text, "Пример речи.")
            self.assertEqual(prof.duration_ms, 1000)

            loaded = load_voice_profile(voices_dir, prof.slug)
            self.assertIsNotNone(loaded)
            self.assertEqual(loaded.name, "Диктор Иван")

            updated = update_voice_profile_meta(voices_dir, prof.slug, ref_text="Обновлённый текст.")
            self.assertEqual(updated.ref_text, "Обновлённый текст.")
            self.assertEqual(len(list_voice_profiles(voices_dir)), 1)

            # Verify F5-TTS, Qwen3-TTS (instruct), and Chatterbox (exaggeration/cfg_weight) payloads
            wav_data = _make_wav_bytes(200)
            out_dir = tmp_dir / "out"
            out_dir.mkdir()
            with patch("core.ai.tts.ai_http_bytes", return_value=(200, {"content-type": "audio/wav"}, wav_data)) as m:
                synthesize_text_chunk(
                    "Тест F5.",
                    out_dir,
                    "f5",
                    engine="f5_tts",
                    app_settings={"ai_allow_local_endpoints": "true"},
                    voice_profile=updated,
                    lang="ru",
                )
                body_f5 = json.loads(m.call_args[1]["data"].decode("utf-8"))
                self.assertIn("ref_audio", body_f5)
                self.assertEqual(body_f5["ref_text"], "Обновлённый текст.")
                self.assertEqual(body_f5["model"], "F5TTS_v1_Base_v2")

                synthesize_text_chunk(
                    "Тест Qwen3.",
                    out_dir,
                    "q3",
                    engine="qwen3_tts",
                    app_settings={"ai_allow_local_endpoints": "true"},
                    voice_profile=updated,
                    instruct="Спокойный дикторский голос",
                    lang="ru",
                )
                body_q3 = json.loads(m.call_args[1]["data"].decode("utf-8"))
                self.assertEqual(body_q3["instruct"], "Спокойный дикторский голос")
                self.assertTrue(body_q3["voice"].startswith("clone:"))

                synthesize_text_chunk(
                    "Тест Chatterbox.",
                    out_dir,
                    "cb",
                    engine="chatterbox",
                    app_settings={"ai_allow_local_endpoints": "true"},
                    exaggeration=0.75,
                    cfg_weight=0.4,
                    lang="ru",
                )
                body_cb = json.loads(m.call_args[1]["data"].decode("utf-8"))
                self.assertAlmostEqual(body_cb["exaggeration"], 0.75)
                self.assertAlmostEqual(body_cb["cfg_weight"], 0.4)

            self.assertTrue(delete_voice_profile(voices_dir, prof.slug))
            self.assertEqual(list_voice_profiles(voices_dir), [])

    def test_export_book_to_m4b_resumes_cached_chapters_and_cleans_cache(self):
        wav_data = _make_wav_bytes(400)
        http_calls = 0

        def _fake_http_fail_on_second(*_args, **_kwargs):
            nonlocal http_calls
            http_calls += 1
            if http_calls == 2:
                raise RuntimeError("Simulated mid-book failure on chapter 2")
            return (200, {"content-type": "audio/wav"}, wav_data)

        def _fake_subproc_ok(cmd, **_kwargs):
            Path(cmd[-1]).write_bytes(b"FAKE_M4B_RESUMED")
            return subprocess.CompletedProcess(cmd, 0, b"", b"")

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            resume_dir = tmp_dir / ".fbc_tts_cache"
            out_m4b = tmp_dir / "resumed.m4b"
            cfg = {"ai_tts_engine": "kokoro", "ai_allow_local_endpoints": "true"}

            # First run: chapter 1 succeeds and caches, chapter 2 fails
            with (
                patch("core.ai.tts.find_ffmpeg_binary", return_value="/usr/bin/ffmpeg"),
                patch("core.ai.tts.find_ffprobe_binary", return_value=""),
                patch("core.ai.tts.ai_http_bytes", side_effect=_fake_http_fail_on_second),
                patch("core.ai.tts._run_subprocess_cancellable", side_effect=_fake_subproc_ok),
            ):
                with self.assertRaises(RuntimeError):
                    export_book_to_m4b(SAMPLE_FB2_AUDIO, out_m4b, app_settings=cfg, resume_dir=resume_dir, resume=True)

            self.assertEqual(http_calls, 2)
            cached_wavs = list(resume_dir.rglob("chapter_*.wav"))
            self.assertEqual(len(cached_wavs), 1)

            # Second run: chapter 1 is reused from cache (only 1 new HTTP call for chapter 2!)
            http_calls_run2 = 0

            def _fake_http_ok(*_args, **_kwargs):
                nonlocal http_calls_run2
                http_calls_run2 += 1
                return (200, {"content-type": "audio/wav"}, wav_data)

            with (
                patch("core.ai.tts.find_ffmpeg_binary", return_value="/usr/bin/ffmpeg"),
                patch("core.ai.tts.find_ffprobe_binary", return_value=""),
                patch("core.ai.tts.ai_http_bytes", side_effect=_fake_http_ok),
                patch("core.ai.tts._run_subprocess_cancellable", side_effect=_fake_subproc_ok),
            ):
                res = export_book_to_m4b(SAMPLE_FB2_AUDIO, out_m4b, app_settings=cfg, resume_dir=resume_dir, resume=True)

            self.assertTrue(out_m4b.is_file())
            self.assertEqual(res.resumed_chapters, 1)
            self.assertEqual(http_calls_run2, 1)
            # Cache folder for the completed job should be cleaned up
            self.assertEqual(list(resume_dir.rglob("chapter_*.wav")), [])

    def test_piper_voice_download_verify_cancel_and_delete(self):
        import hashlib
        import threading

        from core.ai.http import AiCancelledError
        from core.ai.tts_installer import (
            TtsInstallerError,
            delete_piper_voice,
            download_piper_voice,
            list_installed_piper_voices,
        )

        fake_onnx = b"FAKE_ONNX_MODEL_DATA_1234567890"
        fake_cfg = b'{"sample_rate": 22050}'
        expected_sha = hashlib.sha256(fake_onnx).hexdigest()

        class _FakeResp:
            def __init__(self, payload: bytes):
                self._buf = io.BytesIO(payload)
                self.headers = {"Content-Length": str(len(payload))}

            def read(self, n: int = -1) -> bytes:
                return self._buf.read(n)

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        seen_kwargs: list[dict] = []

        def _fake_safe_urlopen(req, **kwargs):
            seen_kwargs.append(kwargs)
            url = req.full_url if hasattr(req, "full_url") else str(req)
            if url.endswith(".onnx.json"):
                return _FakeResp(fake_cfg)
            return _FakeResp(fake_onnx)

        with tempfile.TemporaryDirectory() as tmp:
            voices_dir = Path(tmp) / "piper"
            progress_hits: list[tuple[int, int]] = []

            with patch("core.ai.tts_installer.safe_urlopen", side_effect=_fake_safe_urlopen):
                installed = download_piper_voice(
                    "ru_RU-dmitri-medium",
                    voices_dir,
                    expected_sha256=expected_sha,
                    progress_callback=lambda cur, tot, _lbl: progress_hits.append((cur, tot)),
                )
            self.assertTrue(installed.onnx_path.is_file())
            self.assertTrue(installed.config_path.is_file())
            self.assertEqual(installed.size_bytes, len(fake_onnx))
            self.assertGreaterEqual(len(progress_hits), 1)
            self.assertEqual(len(list_installed_piper_voices(voices_dir)), 1)
            self.assertEqual(len(seen_kwargs), 2)
            for kw in seen_kwargs:
                self.assertTrue(kw.get("require_https"))
                self.assertFalse(kw.get("allow_private_ips"))
                self.assertIsNotNone(kw.get("context"))
                self.assertIn("huggingface.co", kw.get("allowed_hosts") or ())

            # SHA-256 mismatch must raise TtsInstallerError
            with (
                patch("core.ai.tts_installer.safe_urlopen", side_effect=_fake_safe_urlopen),
                self.assertRaises(TtsInstallerError),
            ):
                download_piper_voice("ru_RU-irina-medium", voices_dir, expected_sha256="0" * 64)

            # Pre-cancelled event must raise AiCancelledError
            cancel_ev = threading.Event()
            cancel_ev.set()
            with self.assertRaises(AiCancelledError):
                download_piper_voice("ru_RU-irina-medium", voices_dir, cancel_event=cancel_ev)

            self.assertTrue(delete_piper_voice(voices_dir, "ru_RU-dmitri-medium"))
            self.assertEqual(list_installed_piper_voices(voices_dir), [])

    def test_tts_server_bundle_generation_and_tool_detection(self):
        from core.ai.tts_installer import (
            TTS_SERVER_PRESETS,
            TtsInstallerError,
            detect_local_deploy_tools,
            generate_tts_server_bundle,
        )

        tools = detect_local_deploy_tools()
        self.assertEqual(set(tools.keys()), {"docker", "uv", "python3", "piper", "ffmpeg"})

        with tempfile.TemporaryDirectory() as tmp:
            for preset in TTS_SERVER_PRESETS:
                dest = Path(tmp) / preset.preset_id
                bundle = generate_tts_server_bundle(preset.preset_id, dest)
                self.assertTrue((dest / "README_START.md").is_file())
                if preset.compose_yaml.strip():
                    self.assertTrue((dest / "docker-compose.yml").is_file())
                self.assertEqual(bundle.settings_patch["ai_tts_engine"], preset.engine)
                self.assertEqual(bundle.settings_patch["ai_tts_base_url"], preset.base_url)

            with self.assertRaises(TtsInstallerError):
                generate_tts_server_bundle("nonexistent_preset", Path(tmp) / "bad")

    def test_detail_progress_callback_chunks_and_eta(self):
        from core.ai.tts import AudiobookProgress

        long_para = " ".join(f"Предложение номер {i} для проверки пофрагментного прогресса озвучки." for i in range(1, 25))
        fb2_long = f"""<?xml version="1.0" encoding="utf-8"?>
<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">
  <description><title-info><book-title>Тест</book-title><lang>ru</lang></title-info></description>
  <body><section><title><p>Глава 1</p></title><p>{long_para}</p></section></body>
</FictionBook>""".encode()

        wav_data = _make_wav_bytes(300)
        events: list[AudiobookProgress] = []

        def _fake_subproc(cmd, **_kwargs):
            Path(cmd[-1]).write_bytes(b"FAKE_M4B_PROG")
            return subprocess.CompletedProcess(cmd, 0, b"", b"")

        with tempfile.TemporaryDirectory() as tmp:
            out_m4b = Path(tmp) / "prog.m4b"
            with (
                patch("core.ai.tts.find_ffmpeg_binary", return_value="/usr/bin/ffmpeg"),
                patch("core.ai.tts.find_ffprobe_binary", return_value=""),
                patch("core.ai.tts.ai_http_bytes", return_value=(200, {"content-type": "audio/wav"}, wav_data)),
                patch("core.ai.tts._run_subprocess_cancellable", side_effect=_fake_subproc),
            ):
                export_book_to_m4b(
                    fb2_long,
                    out_m4b,
                    app_settings={"ai_tts_engine": "f5_tts", "ai_allow_local_endpoints": "true"},
                    chapter_indices=[1],
                    detail_progress_callback=events.append,
                )

        self.assertGreaterEqual(len(events), 4)
        # First event must start at 0% (not 100%!) for a single selected chapter
        self.assertEqual(events[0].stage, "synthesizing")
        self.assertEqual(events[0].chunks_done, 0)
        self.assertGreater(events[0].chunks_total, 1)
        self.assertEqual(events[0].percent, 0.0)
        # Percentages must be monotonically non-decreasing up to 100%
        pcts = [e.percent for e in events]
        self.assertEqual(pcts, sorted(pcts))
        self.assertEqual(events[-2].stage, "muxing")
        self.assertEqual(events[-1].stage, "done")
        self.assertEqual(events[-1].percent, 100.0)
        self.assertEqual(events[-1].eta_sec, 0.0)


if __name__ == "__main__":
    unittest.main()
