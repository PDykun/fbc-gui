"""Unit tests for Phase 1 Professional multi-stage audiobook mode (core/ai/tts_director.py)."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core.ai.tts import export_book_to_m4b, make_silence_wav
from core.ai.tts_director import (
    TextBlock,
    apply_validated_replacements,
    convert_accents_for_silero,
    extract_fb2_chapter_blocks,
    prepare_directed_chapter_segments,
)
from core.config import get_default_app_settings

_SAMPLE_FB2 = (
    b'<?xml version="1.0" encoding="utf-8"?>'
    b"<FictionBook><description><title-info>"
    b"<book-title>Test Novel</book-title><lang>ru</lang>"
    b"</title-info></description>"
    b"<body><section>"
    b"<title><p>\xd0\x93\xd0\xbb\xd0\xb0\xd0\xb2\xd0\xb0 1</p></title>"
    b"<epigraph><p>\xd0\x9a\xd1\x80\xd0\xb0\xd1\x82\xd0\xba\xd0\xb8\xd0\xb9 \xd1\x8d\xd0\xbf\xd0\xb8\xd0\xb3\xd1\x80\xd0\xb0\xd1\x84.</p></epigraph>"
    b"<p>\xd0\x92 1812 \xd0\xb3. \xd0\xb4\xd0\xb2\xd0\xb5\xd1\x80\xd1\x8c \xd0\xb7\xd0\xb0\xd0\xba\xd1\x80\xd1\x8b\xd0\xbb\xd0\xb8 \xd0\xbd\xd0\xb0 \xd0\xb7\xd0\xb0\xd0\xbc\xd0\xbe\xd0\xba.</p>"
    b"<empty-line/>"
    b"<p>\xe2\x80\x94 \xd0\xa2\xd0\xb8\xd1\x88\xd0\xb5! \xe2\x80\x94 \xd0\xbf\xd1\x80\xd0\xbe\xd1\x88\xd0\xb5\xd0\xbf\xd1\x82\xd0\xb0\xd0\xbb \xd0\xbe\xd0\xbd.</p>"
    b"<poem><stanza><v>\xd0\x9f\xd0\xb5\xd1\x80\xd0\xb2\xd0\xb0\xd1\x8f \xd1\x81\xd1\x82\xd1\x80\xd0\xbe\xd0\xba\xd0\xb0</v><v>\xd0\x92\xd1\x82\xd0\xbe\xd1\x80\xd0\xb0\xd1\x8f \xd1\x81\xd1\x82\xd1\x80\xd0\xbe\xd0\xba\xd0\xb0</v></stanza></poem>"
    b"</section></body></FictionBook>"
)


class TestTtsDirectorCore(unittest.TestCase):
    def test_extract_fb2_chapter_blocks_preserves_structure(self):
        blocks_map = extract_fb2_chapter_blocks(_SAMPLE_FB2)
        self.assertIn(1, blocks_map)
        kinds = [b.kind for b in blocks_map[1]]
        self.assertEqual(kinds, ["heading", "epigraph", "narration", "scene_break", "dialogue", "poem"])
        self.assertIn("Первая строка\nВторая строка", blocks_map[1][-1].text)

    def test_apply_validated_replacements_guardrails(self):
        src = "В 1812 года дверь закрыли на замок, и все уснули."
        out = apply_validated_replacements(
            src,
            [
                ["1812 года", "тысяча восемьсот двенадцатого года"],
                ["замок", "замо\u0301к"],
                # Should be rejected: missing substring
                ["несуществующий текст", "что-то"],
                # Should be rejected: destructive deletion of long span
                ["дверь закрыли на замо\u0301к, и все уснули.", "ок"],
                # Should be rejected: absurd expansion
                ["все", "x" * 200],
            ],
        )
        self.assertIn("тысяча восемьсот двенадцатого года", out)
        self.assertIn("замо\u0301к", out)
        self.assertIn("и все уснули.", out)

    def test_convert_accents_for_silero(self):
        self.assertEqual(convert_accents_for_silero("замо\u0301к и за\u0301мок"), "зам+ок и з+амок")

    def test_prepare_directed_segments_uses_llm_cache_and_engine_adaptation(self):
        blocks = [
            TextBlock(0, "heading", "Глава 1"),
            TextBlock(1, "narration", "Дверь закрыли на замок."),
            TextBlock(2, "scene_break", ""),
            TextBlock(3, "dialogue", "— Тише! — прошептал он."),
        ]
        llm_reply = json.dumps(
            {
                "blocks": [
                    {"id": 0, "emotion": "calm", "pace": "slow", "pause_ms": 1300, "replacements": []},
                    {
                        "id": 1,
                        "emotion": "tense",
                        "pace": "normal",
                        "pause_ms": 400,
                        "replacements": [["замок", "замо\u0301к"]],
                    },
                    {"id": 3, "emotion": "whisper", "pace": "slow", "pause_ms": 600, "replacements": []},
                ]
            },
            ensure_ascii=False,
        )
        cfg = get_default_app_settings()
        cfg["ai_enabled"] = "true"
        cfg["ai_llm_enabled"] = "true"
        cfg["ai_llm_model"] = "qwen2.5:7b"

        with tempfile.TemporaryDirectory() as tmp:
            cache_db = Path(tmp) / "ai_cache.sqlite"
            with mock.patch("core.ai.tts_director.chat_completion", return_value=llm_reply) as mock_llm:
                # Qwen3-TTS adaptation
                qwen_segs = prepare_directed_chapter_segments(
                    blocks,
                    engine="qwen3_tts",
                    app_settings=cfg,
                    lang="ru",
                    cache_path=cache_db,
                )
                self.assertEqual(mock_llm.call_count, 1)
                self.assertEqual(len(qwen_segs), 3)
                # Scene break stretches pause of preceding narration block to >= 1200ms
                self.assertGreaterEqual(qwen_segs[1].pause_after_ms, 1200)
                self.assertIn("замо\u0301к", qwen_segs[1].text)
                self.assertIn("шёпот", qwen_segs[2].instruct.lower())
                self.assertLess(qwen_segs[2].speed_factor, 1.0)

                # Second call (e.g. Chatterbox) hits AiCache with zero new LLM calls
                cb_segs = prepare_directed_chapter_segments(
                    blocks,
                    engine="chatterbox",
                    app_settings=cfg,
                    lang="ru",
                    cache_path=cache_db,
                )
                self.assertEqual(mock_llm.call_count, 1)
                self.assertAlmostEqual(cb_segs[2].exaggeration or 0.0, 0.30, places=2)
                self.assertAlmostEqual(cb_segs[2].cfg_weight or 0.0, 0.38, places=2)

                # Silero converts combining acute to '+' notation
                sil_segs = prepare_directed_chapter_segments(
                    blocks,
                    engine="silero",
                    app_settings=cfg,
                    lang="ru",
                    cache_path=cache_db,
                )
                self.assertIn("зам+ок", sil_segs[1].text)

    def test_prepare_directed_segments_falls_back_gracefully_on_llm_error(self):
        blocks = [TextBlock(0, "narration", "Обычное предложение.")]
        cfg = get_default_app_settings()
        cfg["ai_enabled"] = "true"
        cfg["ai_llm_enabled"] = "true"
        cfg["ai_llm_model"] = "qwen2.5:7b"

        with mock.patch("core.ai.tts_director.chat_completion", side_effect=RuntimeError("LLM down")):
            segs = prepare_directed_chapter_segments(blocks, engine="qwen3_tts", app_settings=cfg, lang="ru")
        self.assertEqual(len(segs), 1)
        self.assertEqual(segs[0].text, "Обычное предложение.")
        self.assertEqual(segs[0].emotion, "neutral")


class TestProfessionalExportEndToEnd(unittest.TestCase):
    def test_export_book_to_m4b_professional_mode_emits_analyzing_and_uses_prosody(self):
        cfg = get_default_app_settings()
        cfg["ai_enabled"] = "true"
        cfg["ai_llm_enabled"] = "true"
        cfg["ai_llm_model"] = "qwen2.5:7b"
        cfg["ai_tts_engine"] = "qwen3_tts"
        cfg["ai_tts_loudnorm"] = "false"

        llm_reply = json.dumps(
            {
                "blocks": [
                    {"id": 0, "emotion": "calm", "pace": "slow", "pause_ms": 1200, "replacements": []},
                    {"id": 1, "emotion": "calm", "pace": "normal", "pause_ms": 750, "replacements": []},
                    {"id": 2, "emotion": "tense", "pace": "normal", "pause_ms": 400, "replacements": []},
                    {"id": 4, "emotion": "whisper", "pace": "slow", "pause_ms": 500, "replacements": []},
                    {"id": 5, "emotion": "calm", "pace": "slow", "pause_ms": 500, "replacements": []},
                ]
            },
            ensure_ascii=False,
        )
        stages_seen: list[str] = []
        synth_calls: list[dict] = []
        ffmpeg_cmds: list[list[str]] = []

        def _fake_synth(text, out_dir, stem, **kwargs):
            synth_calls.append({"text": text, "instruct": kwargs.get("instruct"), "speed": kwargs.get("speed")})
            return make_silence_wav(Path(out_dir) / f"{stem}.wav", duration_ms=200)

        def _fake_subproc(cmd, **kwargs):
            ffmpeg_cmds.append(list(cmd))
            out_file = Path(cmd[-1])
            if out_file.suffix == ".wav":
                make_silence_wav(out_file, duration_ms=500)
            else:
                out_file.write_bytes(b"fake-m4b")
            return subprocess.CompletedProcess(cmd, 0, b"", b"")

        with tempfile.TemporaryDirectory() as tmp:
            out_m4b = Path(tmp) / "pro.m4b"
            with (
                mock.patch("core.ai.tts_director.chat_completion", return_value=llm_reply),
                mock.patch("core.ai.tts.find_ffmpeg_binary", return_value="/usr/bin/ffmpeg"),
                mock.patch("core.ai.tts.find_ffprobe_binary", return_value=""),
                mock.patch("core.ai.tts.synthesize_text_chunk", side_effect=_fake_synth),
                mock.patch("core.ai.tts._run_subprocess_cancellable", side_effect=_fake_subproc),
            ):
                res = export_book_to_m4b(
                    _SAMPLE_FB2,
                    out_m4b,
                    cfg,
                    engine="qwen3_tts",
                    mode="professional",
                    cache_path=Path(tmp) / "ai_cache.sqlite",
                    use_cover_studio_if_missing=False,
                    resume=False,
                    detail_progress_callback=lambda p: stages_seen.append(p.stage),
                )
            self.assertTrue(res.output_path.is_file())
            self.assertIn("analyzing", stages_seen)
            self.assertIn("synthesizing", stages_seen)
            self.assertIn("done", stages_seen)
            self.assertGreaterEqual(len(synth_calls), 4)
            self.assertTrue(any("шёпот" in str(c["instruct"] or "").lower() for c in synth_calls))
            # Chapter merge applies micro fade-in in professional mode
            self.assertTrue(any("afade=t=in:st=0:d=0.015" in " ".join(cmd) for cmd in ffmpeg_cmds))


class TestAudiobookDialogProModeUiSmoke(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication

        cls._app = QApplication.instance() or QApplication([])

    def test_pro_checkbox_gating_follows_llm_readiness(self):
        from ui.dialogs.audiobook_dialog import AudiobookDialog

        cfg = get_default_app_settings()
        cfg["ai_enabled"] = "true"
        cfg["ai_tts_enabled"] = "true"
        cfg["ai_llm_enabled"] = "false"
        cfg["ai_tts_mode"] = "professional"

        dlg_no_llm = AudiobookDialog(None, "Test", _SAMPLE_FB2, app_settings=cfg)
        try:
            self.assertFalse(dlg_no_llm.chk_pro_mode.isEnabled())
            self.assertFalse(dlg_no_llm.chk_pro_mode.isChecked())
            self.assertTrue(dlg_no_llm.chk_pro_mode.toolTip())
        finally:
            dlg_no_llm.close()
            dlg_no_llm.deleteLater()

        cfg["ai_llm_enabled"] = "true"
        cfg["ai_llm_model"] = "qwen2.5:7b"
        dlg_ok = AudiobookDialog(None, "Test", _SAMPLE_FB2, app_settings=cfg)
        try:
            self.assertTrue(dlg_ok.chk_pro_mode.isEnabled())
            self.assertTrue(dlg_ok.chk_pro_mode.isChecked())
            self.assertTrue(dlg_ok.btn_edit_script.isEnabled())
        finally:
            dlg_ok.close()
            dlg_ok.deleteLater()

    def test_multivoice_role_dispatch_and_custom_edited_script_override(self):
        from core.ai.tts_director import DirectedSegment

        cfg = get_default_app_settings()
        cfg["ai_enabled"] = "true"
        cfg["ai_llm_enabled"] = "true"
        cfg["ai_llm_model"] = "qwen2.5:7b"
        cfg["ai_tts_engine"] = "kokoro"
        cfg["ai_tts_loudnorm"] = "false"

        custom_segs = [
            DirectedSegment(text="Авторский текст.", kind="narration", role="narrator", emotion="calm", pause_after_ms=350),
            DirectedSegment(text="— Привет! — сказал он.", kind="dialogue", role="male", emotion="excited", pause_after_ms=450),
            DirectedSegment(text="— Здравствуй! — ответила она.", kind="dialogue", role="female", emotion="calm", pause_after_ms=450),
        ]
        synth_voices: list[tuple[str, str]] = []

        def _fake_synth(text, out_dir, stem, **kwargs):
            synth_voices.append((text, str(kwargs.get("voice") or "")))
            return make_silence_wav(Path(out_dir) / f"{stem}.wav", duration_ms=150)

        def _fake_subproc(cmd, **kwargs):
            out_file = Path(cmd[-1])
            if out_file.suffix == ".wav":
                make_silence_wav(out_file, duration_ms=500)
            else:
                out_file.write_bytes(b"fake-m4b")
            return subprocess.CompletedProcess(cmd, 0, b"", b"")

        with tempfile.TemporaryDirectory() as tmp:
            out_m4b = Path(tmp) / "multivoice.m4b"
            with (
                mock.patch("core.ai.tts_director.chat_completion") as mock_llm,
                mock.patch("core.ai.tts.find_ffmpeg_binary", return_value="/usr/bin/ffmpeg"),
                mock.patch("core.ai.tts.find_ffprobe_binary", return_value=""),
                mock.patch("core.ai.tts.synthesize_text_chunk", side_effect=_fake_synth),
                mock.patch("core.ai.tts._run_subprocess_cancellable", side_effect=_fake_subproc),
            ):
                export_book_to_m4b(
                    _SAMPLE_FB2,
                    out_m4b,
                    cfg,
                    engine="kokoro",
                    voice="af_heart",
                    mode="professional",
                    role_voices={"male": "am_michael", "female": "af_bella"},
                    directed_scripts={1: custom_segs},
                    use_cover_studio_if_missing=False,
                    resume=False,
                )
            # Edited script bypasses LLM completely
            self.assertEqual(mock_llm.call_count, 0)
            self.assertEqual(
                synth_voices,
                [
                    ("Авторский текст.", "af_heart"),
                    ("— Привет! — сказал он.", "am_michael"),
                    ("— Здравствуй! — ответила она.", "af_bella"),
                ],
            )

    def test_tts_script_dialog_edit_and_role_assignments(self):
        from core.ai.tts_director import DirectedSegment
        from core.ai.xray import extract_fb2_chapters
        from ui.dialogs.tts_script_dialog import TtsScriptDialog

        _t, lang, chapters = extract_fb2_chapters(_SAMPLE_FB2)
        initial = [
            DirectedSegment(text="Исходная реплика", kind="dialogue", role="male", emotion="calm", pause_after_ms=400),
        ]
        dlg = TtsScriptDialog(
            None,
            _SAMPLE_FB2,
            chapters,
            engine="qwen3_tts",
            lang=lang or "ru",
            existing_scripts={1: initial},
            role_voices={"male": "Ryan", "female": "Anna"},
        )
        try:
            self.assertEqual(dlg.table.rowCount(), 1)
            dlg.table.item(0, 5).setText("Отредактированная реплика")
            dlg.table.item(0, 4).setText("800")
            dlg._on_apply()
            scripts = dlg.edited_scripts()
            r_voices, _r_profs = dlg.role_assignments()
            self.assertEqual(scripts[1][0].text, "Отредактированная реплика")
            self.assertEqual(scripts[1][0].pause_after_ms, 800)
            self.assertEqual(scripts[1][0].voice_override, "Ryan")
            self.assertEqual(r_voices["male"], "Ryan")
            self.assertEqual(r_voices["female"], "Anna")
        finally:
            dlg.close()
            dlg.deleteLater()


if __name__ == "__main__":
    unittest.main()
