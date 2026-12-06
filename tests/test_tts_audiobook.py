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


if __name__ == "__main__":
    unittest.main()
