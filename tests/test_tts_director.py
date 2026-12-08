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

    def test_audiobook_dialog_persists_roles_to_parent_settings(self):
        from ui.dialogs.audiobook_dialog import AudiobookDialog

        class _DummyParent:
            def __init__(self):
                self.app_settings = get_default_app_settings()
                self.saved = 0

            def save_app_settings(self):
                self.saved += 1

        parent = _DummyParent()
        dlg = AudiobookDialog(None, "Test", _SAMPLE_FB2, app_settings=parent.app_settings)
        try:
            dlg._app_settings["ai_tts_role_male_voice"] = "am_michael"
            dlg._app_settings["ai_tts_role_female_profile"] = "anna_clone"
            with mock.patch.object(dlg, "parent", return_value=parent):
                dlg._persist_role_settings()
            self.assertEqual(parent.app_settings["ai_tts_role_male_voice"], "am_michael")
            self.assertEqual(parent.app_settings["ai_tts_role_female_profile"], "anna_clone")
            self.assertEqual(parent.saved, 1)
        finally:
            dlg.close()
            dlg.deleteLater()


class TestProfessionalModePolish(unittest.TestCase):
    def test_ruaccent_preserves_llm_homograph_accents(self):
        blocks = [TextBlock(0, "narration", "Дверь закрыли на замок.")]
        llm_reply = json.dumps(
            {
                "blocks": [
                    {
                        "id": 0,
                        "role": "narrator",
                        "emotion": "neutral",
                        "pace": "normal",
                        "pause_ms": 350,
                        "replacements": [["замок", "замо\u0301к"]],
                    }
                ]
            },
            ensure_ascii=False,
        )
        cfg = get_default_app_settings()
        cfg["ai_enabled"] = "true"
        cfg["ai_llm_enabled"] = "true"
        cfg["ai_llm_model"] = "qwen2.5:7b"

        seen_ruaccent_inputs: list[str] = []

        def _fake_norm(txt, apply_ruaccent=False):
            if apply_ruaccent:
                seen_ruaccent_inputs.append(txt)
                return txt.replace("Дверь", "Дв+ерь").replace("закрыли", "закр+ыли")
            return txt

        with (
            mock.patch("core.ai.tts_director.chat_completion", return_value=llm_reply),
            mock.patch("core.ai.tts.normalize_russian_text_for_tts", side_effect=_fake_norm),
        ):
            segs = prepare_directed_chapter_segments(
                blocks,
                engine="silero",
                app_settings=cfg,
                lang="ru",
                use_ruaccent=True,
            )
        self.assertEqual(len(seen_ruaccent_inputs), 1)
        self.assertNotIn("замо\u0301к", seen_ruaccent_inputs[0])
        self.assertIn("XFBCA0X", seen_ruaccent_inputs[0])
        self.assertIn("Дв+ерь", segs[0].text)
        self.assertIn("зам+ок", segs[0].text)

    def test_poetry_preserves_lines_stanzas_and_speaker_change_pause(self):
        poem_fb2 = (
            b'<?xml version="1.0" encoding="utf-8"?>'
            b"<FictionBook><description><title-info><book-title>Verse</book-title><lang>ru</lang></title-info></description>"
            b"<body><section>"
            b"<poem>"
            b"<stanza><v>\xd0\xa1\xd1\x82\xd1\x80\xd0\xbe\xd0\xba\xd0\xb0 1</v><v>\xd0\xa1\xd1\x82\xd1\x80\xd0\xbe\xd0\xba\xd0\xb0 2</v></stanza>"
            b"<stanza><v>\xd0\xa1\xd1\x82\xd1\x80\xd0\xbe\xd0\xba\xd0\xb0 3</v></stanza>"
            b"</poem>"
            b"<p>\xe2\x80\x94 \xd0\x9f\xd1\x80\xd0\xb8\xd0\xb2\xd0\xb5\xd1\x82!</p>"
            b"<p>\xe2\x80\x94 \xd0\x97\xd0\xb4\xd1\x80\xd0\xb0\xd0\xb2\xd1\x81\xd1\x82\xd0\xb2\xd1\x83\xd0\xb9!</p>"
            b"</section></body></FictionBook>"
        )
        blocks = extract_fb2_chapter_blocks(poem_fb2)[1]
        self.assertEqual(blocks[0].kind, "poem")
        self.assertIn("\n\n", blocks[0].text)

        llm_reply = json.dumps(
            {
                "blocks": [
                    {"id": 0, "role": "narrator", "emotion": "calm", "pace": "slow", "pause_ms": 500, "replacements": []},
                    {"id": 1, "role": "male", "emotion": "neutral", "pace": "normal", "pause_ms": 300, "replacements": []},
                    {"id": 2, "role": "female", "emotion": "neutral", "pace": "normal", "pause_ms": 300, "replacements": []},
                ]
            },
            ensure_ascii=False,
        )
        cfg = get_default_app_settings()
        cfg["ai_enabled"] = "true"
        cfg["ai_llm_enabled"] = "true"
        cfg["ai_llm_model"] = "qwen2.5:7b"

        with mock.patch("core.ai.tts_director.chat_completion", return_value=llm_reply):
            segs = prepare_directed_chapter_segments(blocks, engine="kokoro", app_settings=cfg, lang="ru")
        self.assertEqual([s.text for s in segs], ["Строка 1", "Строка 2", "Строка 3", "— Привет!", "— Здравствуй!"])
        self.assertEqual(segs[0].pause_after_ms, 280)
        self.assertEqual(segs[1].pause_after_ms, 550)
        self.assertGreaterEqual(segs[2].pause_after_ms, 650)
        self.assertGreaterEqual(segs[3].pause_after_ms, 650)

    def test_xray_character_hints_loaded_and_injected_into_llm_prompt(self):
        from core.ai.cache import AiCache
        from core.ai.tts_director import load_cached_xray_characters

        with tempfile.TemporaryDirectory() as tmp:
            cache_db = Path(tmp) / "ai_cache.sqlite"
            with AiCache(str(cache_db)) as cache:
                cache.set(
                    "xray_test_key",
                    "xray",
                    {
                        "book_title": "Test Novel",
                        "language": "ru",
                        "entities": [
                            {"name": "Иван Петров", "category": "character", "summary": "Герой"},
                            {"name": "Анна Смирнова", "category": "character", "summary": "Героиня"},
                            {"name": "Петербург", "category": "location", "summary": "Город"},
                        ],
                    },
                    meta={"title": "Test Novel", "count": 3},
                )
            chars = load_cached_xray_characters(cache_db, xml_bytes=_SAMPLE_FB2, book_title="Test Novel")
            self.assertEqual(chars, ["Иван Петров", "Анна Смирнова"])

            captured_prompts: list[str] = []

            def _fake_chat(_cfg, messages, **_kwargs):
                captured_prompts.append(messages[-1]["content"])
                return json.dumps({"blocks": [{"id": 0, "role": "male", "emotion": "calm", "pace": "normal", "pause_ms": 400}]})

            cfg = get_default_app_settings()
            cfg["ai_enabled"] = "true"
            cfg["ai_llm_enabled"] = "true"
            cfg["ai_llm_model"] = "qwen2.5:7b"
            with mock.patch("core.ai.tts_director.chat_completion", side_effect=_fake_chat):
                prepare_directed_chapter_segments(
                    [TextBlock(0, "dialogue", "— Пойдём, — сказал Иван.")],
                    engine="kokoro",
                    app_settings=cfg,
                    lang="ru",
                    known_characters=chars,
                    cache_path=cache_db,
                )
            self.assertEqual(len(captured_prompts), 1)
            self.assertIn("Иван Петров, Анна Смирнова", captured_prompts[0])

    def test_script_json_persistence_and_per_chunk_ollama_atempo_fade(self):
        from core.ai.tts_director import (
            DirectedSegment,
            get_book_scripts_dir,
            load_directed_script,
            save_directed_script,
        )

        cfg = get_default_app_settings()
        cfg["ai_enabled"] = "true"
        cfg["ai_llm_enabled"] = "true"
        cfg["ai_llm_model"] = "qwen2.5:7b"
        cfg["ai_tts_engine"] = "ollama_tts"
        cfg["ai_tts_loudnorm"] = "false"

        segs = [
            DirectedSegment(text="Спокойный медленный фрагмент.", kind="narration", role="narrator", pace="slow", pause_after_ms=400),
            DirectedSegment(text="Быстрая реплика!", kind="dialogue", role="male", pace="fast", pause_after_ms=450),
        ]
        ffmpeg_cmds: list[list[str]] = []

        def _fake_synth(_text, out_dir, stem, **_kwargs):
            return make_silence_wav(Path(out_dir) / f"{stem}.wav", duration_ms=400)

        def _fake_subproc(cmd, **_kwargs):
            ffmpeg_cmds.append(list(cmd))
            out_file = Path(cmd[-1])
            if out_file.suffix == ".wav":
                make_silence_wav(out_file, duration_ms=400)
            else:
                out_file.write_bytes(b"fake-m4b")
            return subprocess.CompletedProcess(cmd, 0, b"", b"")

        with tempfile.TemporaryDirectory() as tmp:
            resume_dir = Path(tmp) / ".fbc_tts_cache"
            sdir = get_book_scripts_dir(resume_dir, _SAMPLE_FB2)
            script_path = save_directed_script(sdir / "chapter_0001_script.json", segs)
            loaded = load_directed_script(script_path)
            self.assertEqual(len(loaded), 2)
            self.assertEqual(loaded[0].pace, "slow")
            self.assertEqual(loaded[1].role, "male")

            out_m4b = Path(tmp) / "ollama_pro.m4b"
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
                    engine="ollama_tts",
                    speed=1.0,
                    mode="professional",
                    resume_dir=resume_dir,
                    resume=True,
                    use_cover_studio_if_missing=False,
                )
            self.assertEqual(mock_llm.call_count, 0)
            joined_cmds = [" ".join(c) for c in ffmpeg_cmds]
            self.assertTrue(any("atempo=0.920" in c and "afade=t=out" in c for c in joined_cmds))
            self.assertTrue(any("atempo=1.080" in c and "afade=t=in:st=0:d=0.015" in c for c in joined_cmds))

    def test_cloning_engines_pad_terminal_punctuation_and_heading_pause(self):
        blocks = [
            TextBlock(0, "heading", "Глава 1"),
            TextBlock(1, "narration", "Фраза без точки"),
            TextBlock(2, "narration", "Фраза в «кавычках»"),
            TextBlock(3, "narration", "Уже с восклицанием!"),
            TextBlock(4, "narration", "«И в кавычках с точкой.»"),
        ]
        cfg = get_default_app_settings()
        cfg["ai_enabled"] = "false"

        f5_segs = prepare_directed_chapter_segments(blocks, engine="f5_tts", app_settings=cfg, lang="ru", use_llm=False)
        self.assertEqual(
            [s.text for s in f5_segs],
            [
                "Глава 1.",
                "Фраза без точки.",
                "Фраза в «кавычках».",
                "Уже с восклицанием!",
                "«И в кавычках с точкой.»",
            ],
        )
        self.assertEqual(f5_segs[0].pause_after_ms, 1500)

        # Non-cloning engines (e.g. kokoro) leave unpunctuated text untouched
        kokoro_segs = prepare_directed_chapter_segments(blocks, engine="kokoro", app_settings=cfg, lang="ru", use_llm=False)
        self.assertEqual(kokoro_segs[0].text, "Глава 1")
        self.assertEqual(kokoro_segs[1].text, "Фраза без точки")

    def test_f5_tts_converts_llm_accents_to_plus_and_sends_ruaccent_flag(self):
        from core.ai.tts import synthesize_text_chunk

        blocks = [TextBlock(0, "narration", "Дверь закрыли на замок.")]
        llm_reply = json.dumps(
            {
                "blocks": [
                    {
                        "id": 0,
                        "role": "narrator",
                        "emotion": "neutral",
                        "pace": "normal",
                        "pause_ms": 350,
                        "replacements": [["замок", "замо\u0301к"]],
                    }
                ]
            },
            ensure_ascii=False,
        )
        cfg = get_default_app_settings()
        cfg["ai_enabled"] = "true"
        cfg["ai_llm_enabled"] = "true"
        cfg["ai_llm_model"] = "qwen2.5:7b"
        cfg["ai_tts_engine"] = "f5_tts"
        cfg["ai_tts_ruaccent"] = "true"

        with mock.patch("core.ai.tts_director.chat_completion", return_value=llm_reply):
            f5_segs = prepare_directed_chapter_segments(blocks, engine="f5_tts", app_settings=cfg, lang="ru")
        self.assertIn("зам+ок", f5_segs[0].text)
        self.assertNotIn("\u0301", f5_segs[0].text)

        sent_payloads: list[dict] = []

        def _fake_http(url, *, data=None, **_kwargs):
            sent_payloads.append(json.loads(data.decode("utf-8")))
            return 200, {"content-type": "audio/wav"}, b"RIFF0000WAVE"

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch("core.ai.tts.ai_http_bytes", side_effect=_fake_http):
                synthesize_text_chunk("Привет.", Path(tmp), "p1", engine="f5_tts", app_settings=cfg)
                synthesize_text_chunk("Привет.", Path(tmp), "p2", engine="f5_tts", app_settings=cfg, use_ruaccent=False)
        self.assertTrue(sent_payloads[0]["ruaccent"])
        self.assertFalse(sent_payloads[1]["ruaccent"])

    def test_qwen3_fetch_tts_voices_passes_model_query_and_falls_back_to_builtin_speakers(self):
        from core.ai.http import AiHttpError
        from core.ai.tts import QWEN3_CUSTOMVOICE_SPEAKERS, fetch_tts_voices

        cfg = get_default_app_settings()
        cfg["ai_tts_engine"] = "qwen3_tts"
        cfg["ai_tts_base_url"] = "http://localhost:8880"
        cfg["ai_tts_model"] = "mlx-community/Qwen3-TTS-12Hz-1.7B-CustomVoice-8bit"

        probed_urls: list[str] = []

        def _fake_http_ok(url, **_kwargs):
            probed_urls.append(url)
            if "?model=" in url:
                return 200, {}, json.dumps({"voices": ["Ryan", "Vivian"]}).encode("utf-8")
            raise AiHttpError("400 Bad Request")

        with mock.patch("core.ai.tts.ai_http_bytes", side_effect=_fake_http_ok):
            voices, _note = fetch_tts_voices(cfg)
        self.assertEqual(voices, ["Ryan", "Vivian"])
        self.assertTrue(probed_urls and "model=mlx-community%2FQwen3-TTS-12Hz-1.7B-CustomVoice-8bit" in probed_urls[0])

        # When mlx_audio.server returns 400/404 (lazy model not loaded), fall back to built-in CustomVoice speakers
        with mock.patch("core.ai.tts.ai_http_bytes", side_effect=AiHttpError("400 Bad Request")):
            fallback_voices, note = fetch_tts_voices(cfg)
        self.assertEqual(fallback_voices, list(QWEN3_CUSTOMVOICE_SPEAKERS))
        self.assertIn("Qwen3-TTS", note)

    def test_qwen3_voice_profile_handling_customvoice_and_mlx_base(self):
        from core.ai.http import AiHttpError
        from core.ai.tts import synthesize_text_chunk
        from core.ai.tts_voices import VoiceProfile

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            wav_file = make_silence_wav(tmp_path / "pavel.wav", duration_ms=100)
            profile = VoiceProfile(
                slug="pavel",
                name="Павел",
                wav_path=wav_file,
                ref_text="Тестовая фраза эталона.",
                lang="ru",
            )

            # 1) CustomVoice model ignores leftover voice clone profile and keeps built-in speaker
            cfg_cv = get_default_app_settings()
            cfg_cv["ai_tts_engine"] = "qwen3_tts"
            cfg_cv["ai_tts_base_url"] = "http://localhost:8880"
            cfg_cv["ai_tts_model"] = "mlx-community/Qwen3-TTS-12Hz-1.7B-CustomVoice-8bit"
            cfg_cv["ai_tts_voice"] = ""

            sent_cv: list[dict] = []

            def _fake_http_cv(_url, *, data=None, **_kwargs):
                sent_cv.append(json.loads(data.decode("utf-8")))
                return 200, {"content-type": "audio/wav"}, b"RIFF0000WAVE"

            with mock.patch("core.ai.tts.ai_http_bytes", side_effect=_fake_http_cv):
                synthesize_text_chunk("Привет.", tmp_path, "cv1", engine="qwen3_tts", app_settings=cfg_cv, voice_profile=profile)
            self.assertEqual(len(sent_cv), 1)
            self.assertNotIn("ref_audio", sent_cv[0])
            self.assertNotIn("ref_text", sent_cv[0])
            self.assertEqual(sent_cv[0]["voice"], "Ryan")

            # 2) MLX Base model on localhost sends local wav_path directly as ref_audio
            cfg_mlx_base = dict(cfg_cv)
            cfg_mlx_base["ai_tts_model"] = "mlx-community/Qwen3-TTS-12Hz-1.7B-Base-8bit"
            sent_mlx: list[dict] = []

            def _fake_http_mlx(_url, *, data=None, **_kwargs):
                sent_mlx.append(json.loads(data.decode("utf-8")))
                return 200, {"content-type": "audio/wav"}, b"RIFF0000WAVE"

            with mock.patch("core.ai.tts.ai_http_bytes", side_effect=_fake_http_mlx):
                synthesize_text_chunk(
                    "Привет.", tmp_path, "mlx1", engine="qwen3_tts", app_settings=cfg_mlx_base, voice_profile=profile
                )
            self.assertEqual(len(sent_mlx), 1)
            self.assertEqual(sent_mlx[0]["ref_audio"], str(wav_file))
            self.assertEqual(sent_mlx[0]["ref_text"], "Тестовая фраза эталона.")
            self.assertEqual(sent_mlx[0]["voice"], "Ryan")

            # 3) Non-MLX model name on localhost retries with local wav_path on HTTP 400 "Reference audio file not found"
            cfg_generic = dict(cfg_cv)
            cfg_generic["ai_tts_model"] = "Qwen/Qwen3-TTS-12Hz-1.7B-Base"
            sent_retry: list[dict] = []

            def _fake_http_retry(_url, *, data=None, **_kwargs):
                payload = json.loads(data.decode("utf-8"))
                sent_retry.append(payload)
                if len(sent_retry) == 1:
                    raise AiHttpError('HTTP 400: {"detail":"Reference audio file not found: UklGR..."}')
                return 200, {"content-type": "audio/wav"}, b"RIFF0000WAVE"

            with mock.patch("core.ai.tts.ai_http_bytes", side_effect=_fake_http_retry):
                synthesize_text_chunk(
                    "Привет.", tmp_path, "ret1", engine="qwen3_tts", app_settings=cfg_generic, voice_profile=profile
                )
            self.assertEqual(len(sent_retry), 2)
            self.assertNotEqual(sent_retry[0]["ref_audio"], str(wav_file))
            self.assertEqual(sent_retry[1]["ref_audio"], str(wav_file))
            self.assertEqual(sent_retry[1]["voice"], "Ryan")

    def test_qwen3_ruaccent_converts_plus_marks_to_combining_acute_in_standard_and_pro_modes(self):
        from core.ai.tts import convert_plus_accents_to_combining

        self.assertEqual(
            convert_plus_accents_to_combining("Дв+ерь зам+ок и 2 + 2 = 4"),
            "Две\u0301рь замо\u0301к и 2 + 2 = 4",
        )

        # 1) Professional mode: shields LLM U+0301 homographs and converts RUAccent '+' to U+0301 for qwen3_tts
        blocks = [TextBlock(0, "narration", "Дверь закрыли на замок.")]
        llm_reply = json.dumps(
            {
                "blocks": [
                    {
                        "id": 0,
                        "role": "narrator",
                        "emotion": "neutral",
                        "pace": "normal",
                        "pause_ms": 350,
                        "replacements": [["замок", "замо\u0301к"]],
                    }
                ]
            },
            ensure_ascii=False,
        )
        cfg = get_default_app_settings()
        cfg["ai_enabled"] = "true"
        cfg["ai_llm_enabled"] = "true"
        cfg["ai_llm_model"] = "qwen2.5:7b"
        cfg["ai_tts_engine"] = "qwen3_tts"
        cfg["ai_tts_ruaccent"] = "true"
        cfg["ai_tts_loudnorm"] = "false"

        def _fake_norm(txt, apply_ruaccent=False):
            if apply_ruaccent:
                return txt.replace("Дверь", "Дв+ерь").replace("закрыли", "закр+ыли")
            return txt

        with (
            mock.patch("core.ai.tts_director.chat_completion", return_value=llm_reply),
            mock.patch("core.ai.tts.normalize_russian_text_for_tts", side_effect=_fake_norm),
        ):
            segs = prepare_directed_chapter_segments(
                blocks,
                engine="qwen3_tts",
                app_settings=cfg,
                lang="ru",
                use_ruaccent=True,
            )
        self.assertIn("Две\u0301рь", segs[0].text)
        self.assertIn("закры\u0301ли", segs[0].text)
        self.assertIn("замо\u0301к", segs[0].text)
        self.assertNotIn("+", segs[0].text)

        # 2) Standard mode: export_book_to_m4b converts RUAccent '+' marks to U+0301 for qwen3_tts
        class _FakeAcc:
            def process_all(self, s):
                return s.replace("дверь", "дв+ерь").replace("замок", "зам+ок")

        seen_texts: list[str] = []

        def _fake_synth(text, out_dir, stem, **_kwargs):
            seen_texts.append(text)
            return make_silence_wav(Path(out_dir) / f"{stem}.wav", duration_ms=150)

        def _fake_subproc(cmd, **_kwargs):
            out_file = Path(cmd[-1])
            if out_file.suffix == ".wav":
                make_silence_wav(out_file, duration_ms=300)
            else:
                out_file.write_bytes(b"fake-m4b")
            return subprocess.CompletedProcess(cmd, 0, b"", b"")

        with tempfile.TemporaryDirectory() as tmp:
            out_m4b = Path(tmp) / "qwen_ruacc.m4b"
            with (
                mock.patch("core.ai.tts._get_ruaccent_instance", return_value=_FakeAcc()),
                mock.patch("core.ai.tts.find_ffmpeg_binary", return_value="/usr/bin/ffmpeg"),
                mock.patch("core.ai.tts.find_ffprobe_binary", return_value=""),
                mock.patch("core.ai.tts.synthesize_text_chunk", side_effect=_fake_synth),
                mock.patch("core.ai.tts._run_subprocess_cancellable", side_effect=_fake_subproc),
            ):
                export_book_to_m4b(
                    _SAMPLE_FB2,
                    out_m4b,
                    cfg,
                    engine="qwen3_tts",
                    mode="standard",
                    use_ruaccent=True,
                    use_cover_studio_if_missing=False,
                    resume=False,
                )
        joined = " ".join(seen_texts)
        self.assertIn("две\u0301рь", joined)
        self.assertIn("замо\u0301к", joined)
        self.assertNotIn("+", joined)


if __name__ == "__main__":
    unittest.main()
