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

    def test_generate_xray_llm_spoiler_free_and_cached(self):
        settings = {
            "ai_enabled": "true",
            "ai_allow_local_endpoints": "true",
            "ai_llm_provider": "ollama",
            "ai_llm_model": "qwen2.5:7b",
        }
        responses = [
            json.dumps({
                "entities": [
                    {
                        "name": "Александр Морозов",
                        "category": "character",
                        "summary": "Капитан, покинувший крепость Арканум.",
                        "aliases": ["Морозов"],
                    },
                    {
                        "name": "Арканум",
                        "category": "location",
                        "summary": "Северная крепость.",
                        "aliases": [],
                    },
                ]
            }),
            json.dumps({
                "entities": [
                    # Duplicate from chapter 1 must be ignored to stay spoiler-free!
                    {
                        "name": "Александр Морозов",
                        "category": "character",
                        "summary": "СПОЙЛЕР из главы 2!",
                        "aliases": [],
                    },
                    {
                        "name": "Елена Соколова",
                        "category": "character",
                        "summary": "Архивариус Совета Хранителей.",
                        "aliases": [],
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
                    cache_path=cache_fp,
                )
                self.assertTrue(g1.used_llm)
                self.assertEqual(mock_llm.call_count, 2)
                by_name = {e.name: e for e in g1.entities}
                self.assertIn("Александр Морозов", by_name)
                self.assertIn("Елена Соколова", by_name)
                self.assertEqual(by_name["Александр Морозов"].first_chapter, 1)
                self.assertNotIn("СПОЙЛЕР", by_name["Александр Морозов"].summary)
                self.assertEqual(by_name["Елена Соколова"].first_chapter, 2)

                # Second call must hit AiCache without calling LLM again
                g2 = generate_xray_glossary(
                    SAMPLE_FB2_RU,
                    settings,
                    lang="ru",
                    use_llm=True,
                    cache_path=cache_fp,
                )
                self.assertEqual(mock_llm.call_count, 2)
                self.assertEqual(len(g2.entities), len(g1.entities))

    def test_generate_wordwise_offline_and_llm(self):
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

        settings = {
            "ai_enabled": "true",
            "ai_allow_local_endpoints": "true",
            "ai_llm_provider": "ollama",
            "ai_llm_model": "qwen2.5:7b",
        }
        llm_reply = json.dumps({
            "hints": [
                {"word": "perspicacious", "lemma": "perspicacious", "hint": "проницательный"},
                {"word": "ephemeral", "lemma": "ephemeral", "hint": "мимолётный"},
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
                    cache_path=cache_fp,
                )
                self.assertTrue(ww_llm.used_llm)
                self.assertEqual(mock_llm.call_count, 1)
                by_word = {h.word: h.hint for h in ww_llm.hints}
                self.assertEqual(by_word["perspicacious"], "проницательный")
                # Cached call
                ww_cached = generate_wordwise_hints(
                    SAMPLE_FB2_EN,
                    settings,
                    target_lang="ru",
                    use_llm=True,
                    cache_path=cache_fp,
                )
                self.assertEqual(mock_llm.call_count, 1)
                self.assertEqual(len(ww_cached.hints), len(ww_llm.hints))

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


if __name__ == "__main__":
    unittest.main()
