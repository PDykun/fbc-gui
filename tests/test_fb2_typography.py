"""Тесты типографского корректора FB2 (OCR-склейка, диалоги, пунктуация, безопасная ёфикация и вкладка UI)."""

import unittest
import xml.etree.ElementTree as ET

from core.fb2.typography import (
    TypographyOptions,
    apply_fb2_typography,
    preview_fb2_typography,
)
from core.fb2_processor import FB2_NS

NS = {"fb": FB2_NS}


def _make_fb2(body_xml: str, extra_body: str = "", ns: str = FB2_NS) -> bytes:
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        f'<FictionBook xmlns="{ns}">'
        "<description><title-info>"
        "<author><first-name>Тест</first-name><last-name>Черный</last-name></author>"
        "<book-title>Еще одна книга - тест...</book-title>"
        "<lang>ru</lang>"
        "</title-info></description>"
        f"<body>{body_xml}</body>"
        f"{extra_body}"
        "</FictionBook>"
    ).encode()


def _body_paragraphs(xml_bytes: bytes) -> list[str]:
    root = ET.fromstring(xml_bytes)
    body = root.find("fb:body", NS)
    assert body is not None
    return ["".join(p.itertext()) for p in body.findall(".//fb:section/fb:p", NS)]


class TestFb2Typography(unittest.TestCase):
    def test_ocr_merge_mid_sentence_and_hyphen_wrap_preserves_inline_and_compounds(self):
        xml = _make_fb2(
            "<section><title><p>Глава 1</p></title>"
            "<p>Он долго смотрел на далекие <emphasis>огни</emphasis> и думал о том,</p>"
            "<p>что завтра придется начинать все с начала</p>"
            "<p>без какой-либо поддержки.</p>"
            "<p>На столе лежала старая записка с пере-</p>"
            "<p>носом длинного слова.</p>"
            "<p>В комнате стоял кто-</p>"
            "<p>то совершенно незнакомый.</p>"
            "<empty-line/>"
            "<p>После пустой строки новый абзац не должен склеиваться</p>"
            "<p>— А диалог тем более не склеивается.</p>"
            "<poem><stanza><v>Строка первая без точки</v><v>строка вторая стиха</v></stanza></poem>"
            "</section>"
        )
        opts = TypographyOptions(
            merge_ocr_paragraphs=True,
            normalize_dialogues=False,
            fix_punctuation_and_spaces=False,
            yoficate=False,
        )
        res = apply_fb2_typography(xml, options=opts)
        self.assertEqual(res.ocr_merged, 4)
        self.assertGreaterEqual(len(res.samples), 4)
        paras = _body_paragraphs(res.xml_bytes)
        self.assertEqual(
            paras[0],
            "Он долго смотрел на далекие огни и думал о том, что завтра придется начинать все с начала без какой-либо поддержки.",
        )
        self.assertEqual(paras[1], "На столе лежала старая записка с переносом длинного слова.")
        self.assertEqual(paras[2], "В комнате стоял кто-то совершенно незнакомый.")
        self.assertEqual(paras[3], "После пустой строки новый абзац не должен склеиваться")
        self.assertEqual(paras[4], "— А диалог тем более не склеивается.")

        root = ET.fromstring(res.xml_bytes)
        emph = root.find(".//fb:body//fb:emphasis", NS)
        self.assertIsNotNone(emph)
        self.assertEqual(emph.text, "огни")

        verses = [v.text for v in root.findall(".//fb:poem//fb:v", NS)]
        self.assertEqual(verses, ["Строка первая без точки", "строка вторая стиха"])

    def test_dialogue_normalization_leading_and_attribution(self):
        xml = _make_fb2(
            "<section><title><p>Глава 1</p></title>"
            "<p>- Привет, - сказал он, - как дела?</p>"
            "<p>--   Все отлично! – ответила она.</p>"
            "<p>—Без пробела в начале.</p>"
            "<p>-5 градусов на улице.</p>"
            "</section>"
        )
        opts = TypographyOptions(
            merge_ocr_paragraphs=False,
            normalize_dialogues=True,
            fix_punctuation_and_spaces=False,
            yoficate=False,
        )
        res = apply_fb2_typography(xml, options=opts)
        self.assertGreaterEqual(res.dialogues_normalized, 3)
        paras = _body_paragraphs(res.xml_bytes)
        self.assertEqual(paras[0], "—\u00a0Привет,\u00a0— сказал он,\u00a0— как дела?")
        self.assertEqual(paras[1], "—\u00a0Все отлично!\u00a0— ответила она.")
        self.assertEqual(paras[2], "—\u00a0Без пробела в начале.")
        self.assertEqual(paras[3], "-5 градусов на улице.")

    def test_punctuation_spaces_ellipsis_dashes_quotes_and_url_protection(self):
        xml = _make_fb2(
            "<section><title><p>Глава 1</p></title>"
            '<p>Привет  ,   мир ...  Он сказал : "Это - "тест"  (  да )" .</p>'
            "<p>Ссылка https://site.test/a...b - работает.</p>"
            '<p>English text with "quotes" stays plain.</p>'
            "</section>"
        )
        opts = TypographyOptions(
            merge_ocr_paragraphs=False,
            normalize_dialogues=False,
            fix_punctuation_and_spaces=True,
            yoficate=False,
        )
        res = apply_fb2_typography(xml, options=opts)
        self.assertGreaterEqual(res.punctuation_fixed, 2)
        paras = _body_paragraphs(res.xml_bytes)
        self.assertEqual(paras[0], "Привет, мир… Он сказал: «Это\u00a0— „тест“ (да)».")
        self.assertEqual(paras[1], "Ссылка https://site.test/a...b\u00a0— работает.")
        self.assertEqual(paras[2], 'English text with "quotes" stays plain.')

    def test_safe_yofication_unambiguous_only_and_skips_homographs_and_exclusions(self):
        xml = _make_fb2(
            "<section><title><p>Глава 1</p></title>"
            "<p>Еще вчера черный самолет пришел, ЕЩЕ один ребенок идет вперед.</p>"
            "<p>Все смотрели в небо, мел лежал рядом, берет упал, осел и черт, весел поем, передохнем.</p>"
            "<p>Чернила и желток, тепло, легко, ученик принял решение.</p>"
            "<p><code>еще черный</code></p>"
            "</section>",
            extra_body='<body name="notes"><section><p>Еще примечание черный.</p></section></body>',
        )
        opts = TypographyOptions(
            merge_ocr_paragraphs=False,
            normalize_dialogues=False,
            fix_punctuation_and_spaces=False,
            yoficate=True,
        )
        res = apply_fb2_typography(xml, options=opts)
        self.assertEqual(res.yoficated_words, 8)
        paras = _body_paragraphs(res.xml_bytes)
        self.assertEqual(
            paras[0],
            "Ещё вчера чёрный самолёт пришёл, ЕЩЁ один ребёнок идёт вперёд.",
        )
        self.assertEqual(
            paras[1],
            "Все смотрели в небо, мел лежал рядом, берет упал, осел и черт, весел поем, передохнем.",
        )
        self.assertEqual(
            paras[2],
            "Чернила и желток, тепло, легко, ученик принял решение.",
        )
        self.assertEqual(paras[3], "еще черный")

        root = ET.fromstring(res.xml_bytes)
        book_title = root.find(".//fb:description//fb:book-title", NS)
        self.assertEqual(book_title.text, "Еще одна книга - тест...")
        notes_p = root.find('.//fb:body[@name="notes"]//fb:p', NS)
        self.assertEqual(notes_p.text, "Еще примечание черный.")

    def test_preserves_default_namespace_without_ns0_prefix(self):
        xml = _make_fb2(
            "<section><title><p>Глава 1</p></title><p>- Привет...</p></section>",
            ns="http://www.gribuser.ru/xml/fictionbook/2.1",
        )
        res = preview_fb2_typography(xml)
        self.assertGreater(res.total_changes, 0)
        decoded = res.xml_bytes.decode("utf-8")
        self.assertIn('<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.1">', decoded)
        self.assertNotIn("ns0:", decoded)

    def test_inspector_dialog_typography_tab_preview_and_apply(self):
        from PyQt6.QtWidgets import QApplication

        from ui.dialogs.inspector import BookInspectorDialog

        app = QApplication.instance() or QApplication([])
        xml = _make_fb2(
            "<section><title><p>Глава 1</p></title>"
            "<p>Разорванный абзац без точки в конце</p>"
            "<p>продолжается на следующей строке.</p>"
            "<p>- Привет, мир...</p>"
            "</section>"
        )
        report = {
            "xml_valid_strict": True,
            "xml_recovered": False,
            "encoding": "utf-8",
            "warnings": [],
            "chapter_count": 1,
            "paragraph_count": 3,
            "footnotes_count": 0,
            "toc": [{"title": "Глава 1", "children": []}],
            "images": [],
        }
        dlg = BookInspectorDialog(None, "typo_test.fb2", report, source_format="FB2", xml_bytes=xml)
        try:
            self.assertEqual(dlg.tabs.count(), 5)
            dlg.tabs.setCurrentIndex(4)
            app.processEvents()

            self.assertIsNotNone(dlg._typo_preview_result)
            self.assertGreater(dlg._typo_preview_result.total_changes, 0)
            self.assertGreater(dlg.typo_samples_list.count(), 0)
            self.assertFalse(dlg.btn_apply_clean.isEnabled())

            dlg.chk_typo_apply.setChecked(True)
            app.processEvents()
            self.assertTrue(dlg.btn_apply_clean.isEnabled())

            dlg._on_apply_clean_clicked()
            self.assertEqual(dlg.clean_action, "apply_queue")
            self.assertIsNotNone(dlg.typography_options)
            self.assertTrue(dlg.typography_options.merge_ocr_paragraphs)
            self.assertTrue(dlg.typography_options.normalize_dialogues)
            self.assertEqual(dlg.selected_match_ids, [])
        finally:
            dlg.close()
            dlg.deleteLater()
            app.processEvents()


if __name__ == "__main__":
    unittest.main()
