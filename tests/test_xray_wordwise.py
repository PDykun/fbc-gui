"""Tests for Stage 3: Spoiler-free X-Ray glossary, Word Wise hints, FB2 injection, Kindle .asc export, and CLI."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core.ai.xray import (
    WORDWISE_SECTION_ID,
    XRAY_SECTION_ID,
    WordWiseHint,
    WordWiseResult,
    XRayEntity,
    XRayGlossary,
    export_kindle_xray_sqlite,
    extract_fb2_chapters,
    generate_wordwise_hints,
    generate_xray_glossary,
    inject_xray_and_wordwise_into_fb2,
)
from fbc_cli import main as cli_main

SAMPLE_FB2_RU = """<?xml version="1.0" encoding="utf-8"?>
<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">
  <description>
    <title-info>
      <book-title>Хроники Северного Предела</book-title>
      <lang>ru</lang>
    </title-info>
  </description>
  <body>
    <section>
      <title><p>Глава 1. Дорога в Арканум</p></title>
      <p>Ранним утром капитан Александр Морозов покинул крепость Арканум вместе со старым хронометристом.</p>
      <p>Жители города Арканум давно шептались, что капитан Александр Морозов владеет древним астролябием и феноменальной эрудицией.</p>
      <p>Вечером они пересекли ущелье и заметили необычную констелляцию над северным хребтом.</p>
    </section>
    <section>
      <title><p>Глава 2. Совет Хранителей</p></title>
      <p>В зале заседаний архивариус Елена Соколова представила пергамент и показала его капитану Александр Морозов.</p>
      <p>Мудрая Елена Соколова объяснила, что кристалл из крепости Арканум способен остановить бурю.</p>
    </section>
  </body>
  <body name="notes">
    <section id="n1">
      <title><p>1</p></title>
      <p>Сноска не должна попадать в главы X-Ray.</p>
    </section>
  </body>
</FictionBook>
""".encode()

SAMPLE_FB2_EN = b"""<?xml version="1.0" encoding="utf-8"?>
<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">
  <description>
    <title-info>
      <book-title>The Obscure Observatory</book-title>
      <lang>en</lang>
    </title-info>
  </description>
  <body>
    <section>
      <title><p>Chapter 1. Arrival</p></title>
      <p>The perspicacious astronomer examined the ephemeral nebula through an antiquated brass telescope.</p>
      <p>Young Arthur Pendelton greeted the perspicacious scholar in the quiet courtyard of Eldoria.</p>
      <p>Later Arthur Pendelton walked across Eldoria under a luminescent sky.</p>
    </section>
  </body>
</FictionBook>
"""


class TestXRayAndWordWise(unittest.TestCase):
    def test_extract_fb2_chapters_ignores_notes_and_injected_sections(self):
        title, lang, chapters = extract_fb2_chapters(SAMPLE_FB2_RU)
        self.assertEqual(title, "Хроники Северного Предела")
        self.assertEqual(lang, "ru")
        self.assertEqual(len(chapters), 2)
        self.assertEqual(chapters[0].index, 1)
        self.assertIn("Арканум", chapters[0].title)
        self.assertNotIn("Сноска не должна", "".join(c.text for c in chapters))

        # Inject glossary and ensure re-extraction skips injected sections
        glossary = XRayGlossary(
            book_title=title,
            language="ru",
            entities=[XRayEntity(name="Александр Морозов", category="character", first_chapter=1, summary="Капитан.")],
            chapters_analyzed=2,
        )
        injected = inject_xray_and_wordwise_into_fb2(SAMPLE_FB2_RU, glossary=glossary, lang="ru")
        _, _, chapters_after = extract_fb2_chapters(injected)
        self.assertEqual(len(chapters_after), 2)

    def test_generate_xray_offline_fallback(self):
        glossary = generate_xray_glossary(SAMPLE_FB2_RU, app_settings={}, lang="ru", use_llm=False)
        self.assertFalse(glossary.used_llm)
        self.assertEqual(glossary.chapters_analyzed, 2)
        names = [e.name for e in glossary.entities]
        self.assertTrue(any("Арканум" in n for n in names), f"Expected Арканум in {names}")
        self.assertTrue(any("Александр Морозов" in n for n in names), f"Expected Александр Морозов in {names}")

    def test_generate_xray_llm_two_stage_merge_spoiler_free_and_cached(self):
        # Note: ai_allow_local_endpoints omitted intentionally to verify default "true" for Ollama
        settings = {
            "ai_enabled": "true",
            "ai_llm_provider": "ollama",
            "ai_llm_model": "qwen2.5:7b",
        }
        responses = [
            # Stage 1 — Chapter 1
            json.dumps({
                "entities": [
                    {
                        "name": "Капитан Морозов",
                        "category": "character",
                        "fact": "Капитан, покинувший крепость Арканум со старым хронометристом.",
                        "aliases": ["Морозов"],
                    },
                    {
                        "name": "Арканум",
                        "category": "location",
                        "fact": "Северная крепость и город, откуда отправляется экспедиция.",
                        "aliases": [],
                    },
                ]
            }),
            # Stage 1 — Chapter 2 (introduces fuller name + new character)
            json.dumps({
                "entities": [
                    {
                        "name": "Александр Морозов",
                        "category": "character",
                        "fact": "Капитан, присутствующий на Совете Хранителей.",
                        "aliases": ["Капитан Морозов"],
                    },
                    {
                        "name": "Елена Соколова",
                        "category": "character",
                        "fact": "Архивариус Совета Хранителей, хранительница древнего пергамента.",
                        "aliases": [],
                    },
                ]
            }),
            # Stage 2 — Global consolidation & entity resolution
            json.dumps({
                "entities": [
                    {
                        "name": "Александр Морозов",
                        "category": "character",
                        "first_chapter": 1,
                        "aliases": ["Капитан Морозов", "Морозов"],
                        "summary": "Капитан, покинувший северную крепость Арканум и владеющий древним астролябием.",
                    },
                    {
                        "name": "Арканум",
                        "category": "location",
                        "first_chapter": 1,
                        "aliases": [],
                        "summary": "Северная крепость и город, откуда начинается путь героев.",
                    },
                    {
                        "name": "Елена Соколова",
                        "category": "character",
                        "first_chapter": 2,
                        "aliases": [],
                        "summary": "Мудрый архивариус Совета Хранителей.",
                    },
                ]
            }),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            cache_fp = Path(tmp) / "ai_cache.sqlite"
            with patch("core.ai.xray.chat_completion", side_effect=responses) as mock_llm:
                g1 = generate_xray_glossary(
                    SAMPLE_FB2_RU,
                    settings,
                    lang="ru",
                    use_llm=True,
                    fallback_to_offline=False,
                    cache_path=cache_fp,
                )
                self.assertTrue(g1.used_llm)
                # 2 Stage-1 chapter calls + 1 Stage-2 consolidation call
                self.assertEqual(mock_llm.call_count, 3)
                by_name = {e.name: e for e in g1.entities}
                self.assertIn("Александр Морозов", by_name)
                self.assertIn("Елена Соколова", by_name)
                self.assertNotIn("Капитан Морозов", by_name)
                self.assertEqual(by_name["Александр Морозов"].first_chapter, 1)
                self.assertIn("Капитан Морозов", by_name["Александр Морозов"].aliases)
                self.assertEqual(by_name["Елена Соколова"].first_chapter, 2)

                # Second call must hit AiCache without calling LLM again
                g2 = generate_xray_glossary(
                    SAMPLE_FB2_RU,
                    settings,
                    lang="ru",
                    use_llm=True,
                    fallback_to_offline=False,
                    cache_path=cache_fp,
                )
                self.assertEqual(mock_llm.call_count, 3)
                self.assertEqual(len(g2.entities), len(g1.entities))

    def test_xray_stage2_filters_late_spoilers_and_merges_aliases(self):
        from core.ai.xray import _RawEntityRecord, _select_introductory_facts

        rec = _RawEntityRecord(
            name="Магистр Данияр",
            first_chapter=1,
            aliases=["Учитель", "Магистр"],
            facts=[
                (1, "Наставник главной героини в Школе Чародеев."),
                (2, "Отправляет ученицу на практику в Догеву."),
                (12, "Оказывается тайным предателем ордена!"),
            ],
        )
        intro_facts = _select_introductory_facts(rec, max_facts=4)
        joined = " ".join(intro_facts)
        self.assertIn("Наставник", joined)
        self.assertIn("Догеву", joined)
        self.assertNotIn("предателем", joined)

    def test_xray_no_silent_offline_fallback_on_llm_error_or_unready(self):
        from core.ai.xray import XRayError

        # Unconfigured LLM with fallback_to_offline=False must raise XRayError
        with self.assertRaises(XRayError):
            generate_xray_glossary(
                SAMPLE_FB2_RU,
                app_settings={"ai_enabled": "false"},
                lang="ru",
                use_llm=True,
                fallback_to_offline=False,
            )

        # Configured LLM that fails must raise XRayError instead of silently falling back to regex
        settings = {
            "ai_enabled": "true",
            "ai_llm_provider": "ollama",
            "ai_llm_model": "qwen2.5:7b",
        }
        with patch("core.ai.xray.chat_completion", side_effect=RuntimeError("connection refused")):
            with self.assertRaises(XRayError):
                generate_xray_glossary(
                    SAMPLE_FB2_RU,
                    settings,
                    lang="ru",
                    use_llm=True,
                    fallback_to_offline=False,
                )

    def test_xray_chunking_and_truncated_json_salvage(self):
        from core.ai.xray import _extract_json_object, _split_chapter_text

        long_para = "Вольха Редная шла по длинной дороге к долине Догева. " * 60
        long_text = "\n".join([long_para] * 4)
        chunks = _split_chapter_text(long_text, chunk_chars=2500, overlap=200)
        self.assertGreaterEqual(len(chunks), 3)
        self.assertTrue(all(len(c) <= 2600 for c in chunks))

        truncated = (
            '{"entities": [{"name": "Магистр Данияр", "category": "character", '
            '"aliases": ["Учитель"], "fact": "Наставник героини."}, '
            '{"name": "Догева", "category": "loca'
        )
        salvaged = _extract_json_object(truncated)
        self.assertEqual(len(salvaged.get("entities", [])), 1)
        self.assertEqual(salvaged["entities"][0]["name"], "Магистр Данияр")

    def test_offline_extractor_preserves_apostrophe_and_folds_russian_cases(self):
        fb2_ru = """<?xml version="1.0" encoding="utf-8"?>
<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">
  <description>
    <title-info>
      <book-title>Тест падежей</book-title>
      <lang>ru</lang>
    </title-info>
  </description>
  <body>
    <section>
      <title><p>Глава 1</p></title>
      <p>Письмо написал благородный Арр'акктур и передал его гонцу.</p>
      <p>Позже благородный Арр'акктур встретил нашего Учителя у ворот.</p>
      <p>Наш Учитель внимательно прочитал свиток, а Учителя ждала дорога.</p>
    </section>
  </body>
</FictionBook>
""".encode()
        glossary = generate_xray_glossary(fb2_ru, app_settings={}, lang="ru", use_llm=False)
        names = [e.name for e in glossary.entities]
        self.assertTrue(any("Арр'акктур" in n for n in names), f"Expected Арр'акктур in {names}")
        self.assertNotIn("Арр", names)
        teacher_entries = [n for n in names if n.lower().startswith("учител")]
        self.assertEqual(len(teacher_entries), 1, f"Expected folded teacher entry, got {teacher_entries}")

    def test_generate_wordwise_offline_and_llm(self):
        from core.ai.xray import XRayError

        ww_off = generate_wordwise_hints(
            SAMPLE_FB2_EN,
            app_settings={},
            target_lang="ru",
            use_llm=False,
            difficulty="medium",
        )
        self.assertEqual(ww_off.source_lang, "en")
        self.assertEqual(ww_off.target_lang, "ru")
        self.assertFalse(ww_off.used_llm)
        words = {h.word for h in ww_off.hints}
        self.assertIn("perspicacious", words)
        self.assertIn("ephemeral", words)
        # Proper nouns must not leak into Word Wise rare words
        self.assertNotIn("eldoria", words)
        self.assertNotIn("pendelton", words)
        # Offline mode must not disguise raw book sentences as definitions
        for h in ww_off.hints:
            self.assertIn("LLM", h.hint)

        settings = {
            "ai_enabled": "true",
            "ai_llm_provider": "ollama",
            "ai_llm_model": "qwen2.5:7b",
        }
        llm_reply = json.dumps({
            "hints": [
                {"word": "perspicacious", "lemma": "perspicacious", "hint": "проницательный, обладающий острым умом"},
                {"word": "ephemeral", "lemma": "ephemeral", "hint": "мимолётный, недолговечный"},
                # Duplicate lemma must be skipped
                {"word": "ephemerally", "lemma": "ephemeral", "hint": "дубликат"},
                # Verbatim copied book sentence must be rejected
                {
                    "word": "antiquated",
                    "lemma": "antiquated",
                    "hint": "The perspicacious astronomer examined the ephemeral nebula through an antiquated brass telescope.",
                },
            ]
        })
        with tempfile.TemporaryDirectory() as tmp:
            cache_fp = Path(tmp) / "ai_cache.sqlite"
            with patch("core.ai.xray.chat_completion", return_value=llm_reply) as mock_llm:
                ww_llm = generate_wordwise_hints(
                    SAMPLE_FB2_EN,
                    settings,
                    target_lang="ru",
                    use_llm=True,
                    fallback_to_offline=False,
                    cache_path=cache_fp,
                )
                self.assertTrue(ww_llm.used_llm)
                self.assertEqual(mock_llm.call_count, 1)
                by_word = {h.word: h.hint for h in ww_llm.hints}
                self.assertEqual(by_word["perspicacious"], "проницательный, обладающий острым умом")
                self.assertIn("ephemeral", by_word)
                self.assertNotIn("ephemerally", by_word)
                self.assertNotIn("antiquated", by_word)
                # Cached call
                ww_cached = generate_wordwise_hints(
                    SAMPLE_FB2_EN,
                    settings,
                    target_lang="ru",
                    use_llm=True,
                    fallback_to_offline=False,
                    cache_path=cache_fp,
                )
                self.assertEqual(mock_llm.call_count, 1)
                self.assertEqual(len(ww_cached.hints), len(ww_llm.hints))

        # No silent offline fallback when LLM is requested and unconfigured or fails
        with self.assertRaises(XRayError):
            generate_wordwise_hints(
                SAMPLE_FB2_EN,
                app_settings={"ai_enabled": "false"},
                target_lang="ru",
                use_llm=True,
                fallback_to_offline=False,
            )
        with patch("core.ai.xray.chat_completion", side_effect=RuntimeError("timed out")):
            with self.assertRaises(XRayError):
                generate_wordwise_hints(
                    SAMPLE_FB2_EN,
                    settings,
                    target_lang="ru",
                    use_llm=True,
                    fallback_to_offline=False,
                )

    def test_xray_num_ctx_defaults_and_override(self):
        from core.ai.xray import _local_chunk_chars_for_ctx, _resolve_xray_num_ctx

        # Ollama with global "auto" defaults to 4096 specifically for X-Ray/Word Wise
        self.assertEqual(_resolve_xray_num_ctx({"ai_llm_provider": "ollama", "ai_llm_num_ctx": "auto"}, None), 4096)
        self.assertEqual(_resolve_xray_num_ctx({"ai_llm_provider": "ollama", "ai_llm_num_ctx": "8192"}, None), 8192)
        self.assertEqual(_resolve_xray_num_ctx({"ai_llm_provider": "ollama", "ai_llm_num_ctx": "8192"}, 2048), 2048)
        self.assertIsNone(_resolve_xray_num_ctx({"ai_llm_provider": "openai", "ai_llm_num_ctx": "4096"}, 4096))
        self.assertEqual(_local_chunk_chars_for_ctx(2048), 1800)
        self.assertEqual(_local_chunk_chars_for_ctx(4096), 3000)
        self.assertEqual(_local_chunk_chars_for_ctx(8192), 5000)

    def test_inject_xray_and_wordwise_idempotent(self):
        glossary = XRayGlossary(
            book_title="Test",
            language="ru",
            entities=[
                XRayEntity(name="Александр Морозов", category="character", first_chapter=1, summary="Капитан."),
                XRayEntity(name="Арканум", category="location", first_chapter=1, summary="Крепость."),
            ],
            chapters_analyzed=2,
        )
        wordwise = WordWiseResult(
            book_title="Test",
            source_lang="en",
            target_lang="ru",
            hints=[WordWiseHint(word="ephemeral", lemma="ephemeral", hint="мимолётный")],
        )
        out1 = inject_xray_and_wordwise_into_fb2(SAMPLE_FB2_RU, glossary=glossary, wordwise=wordwise, lang="ru")
        txt1 = out1.decode("utf-8")
        self.assertNotIn("ns0:", txt1)
        self.assertEqual(txt1.count(XRAY_SECTION_ID), 1)
        self.assertEqual(txt1.count(WORDWISE_SECTION_ID), 1)
        self.assertIn("Александр Морозов", txt1)
        self.assertIn("мимолётный", txt1)

        # Re-injection must replace existing sections instead of duplicating them
        out2 = inject_xray_and_wordwise_into_fb2(out1, glossary=glossary, wordwise=wordwise, lang="ru")
        txt2 = out2.decode("utf-8")
        self.assertEqual(txt2.count(XRAY_SECTION_ID), 1)
        self.assertEqual(txt2.count(WORDWISE_SECTION_ID), 1)

    def test_export_kindle_xray_sqlite_schema_and_rows(self):
        glossary = XRayGlossary(
            book_title="Test",
            language="ru",
            entities=[
                XRayEntity(name="Александр Морозов", category="character", first_chapter=1, summary="Капитан.", occurrences=5),
                XRayEntity(name="Арканум", category="location", first_chapter=1, summary="Крепость.", occurrences=3),
            ],
            chapters_analyzed=2,
        )
        with tempfile.TemporaryDirectory() as tmp:
            asc_path = Path(tmp) / "XRAY.entities.B00TEST123.asc"
            saved = export_kindle_xray_sqlite(glossary, asc_path, asin="B00TEST123")
            self.assertEqual(saved, asc_path)
            self.assertTrue(asc_path.is_file())

            conn = sqlite3.connect(str(asc_path))
            try:
                tables = {
                    row[0]
                    for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
                }
                self.assertTrue({"book_metadata", "entity", "entity_description", "occurrence", "type", "string"}.issubset(tables))
                meta = conn.execute("SELECT num_people, num_terms FROM book_metadata").fetchone()
                self.assertEqual(meta, (1, 1))
                entities = conn.execute("SELECT label, type, count FROM entity ORDER BY id").fetchall()
                self.assertEqual(entities, [("Александр Морозов", 1, 5), ("Арканум", 2, 3)])
                descs = conn.execute("SELECT text, source_wildcard FROM entity_description ORDER BY entity").fetchall()
                self.assertEqual(descs[0], ("[Ch. 1] Капитан.", "B00TEST123"))
            finally:
                conn.close()

    def test_cli_xray_subcommand_end_to_end(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            in_fb2 = tmp_dir / "book.fb2"
            in_fb2.write_bytes(SAMPLE_FB2_EN)
            out_fb2 = tmp_dir / "book_with_xray.fb2"
            out_asc = tmp_dir / "XRAY.entities.TESTASIN.asc"

            rc = cli_main([
                "--data-dir",
                str(tmp_dir / "cfg"),
                "xray",
                str(in_fb2),
                "--lang",
                "en",
                "--wordwise",
                "--no-llm",
                "--out-fb2",
                str(out_fb2),
                "--kindle-asc",
                str(out_asc),
                "--asin",
                "TESTASIN",
            ])
            self.assertEqual(rc, 0)
            self.assertTrue(out_fb2.is_file())
            self.assertTrue(out_asc.is_file())
            out_txt = out_fb2.read_text(encoding="utf-8")
            self.assertIn(XRAY_SECTION_ID, out_txt)
            self.assertIn(WORDWISE_SECTION_ID, out_txt)

    def test_xray_dialog_disables_llm_checkbox_when_unconfigured(self):
        from PyQt6.QtWidgets import QApplication

        from ui.dialogs.xray_dialog import XRayDialog

        app = QApplication.instance() or QApplication([])
        self.assertIsNotNone(app)

        dlg_off = XRayDialog(None, "Test", SAMPLE_FB2_RU, app_settings={"ai_enabled": "false"})
        try:
            self.assertIn(dlg_off.chk_xray_llm.text(), ("Использовать LLM", "Use LLM"))
            self.assertFalse(dlg_off.chk_xray_llm.isEnabled())
            self.assertFalse(dlg_off.chk_xray_llm.isChecked())
            self.assertTrue(bool(dlg_off.chk_xray_llm.toolTip()))
            self.assertFalse(dlg_off.combo_xray_ctx.isEnabled())
        finally:
            dlg_off.close()
            dlg_off.deleteLater()

        dlg_on = XRayDialog(
            None,
            "Test",
            SAMPLE_FB2_RU,
            app_settings={
                "ai_enabled": "true",
                "ai_llm_provider": "ollama",
                "ai_llm_model": "qwen2.5:7b",
            },
        )
        try:
            self.assertTrue(dlg_on.chk_xray_llm.isEnabled())
            self.assertTrue(dlg_on.chk_xray_llm.isChecked())
            self.assertTrue(dlg_on.combo_xray_ctx.isEnabled())
        finally:
            dlg_on.close()
            dlg_on.deleteLater()


if __name__ == "__main__":
    unittest.main()
