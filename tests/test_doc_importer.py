"""Unit-тесты импорта DOCX, TXT и Markdown (.md), обратной записи метаданных и безопасности."""

import base64
import os
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile

from core.doc_importer import (
    DocImportError,
    docx_to_fb2_bytes,
    md_to_fb2_bytes,
    txt_to_fb2_bytes,
)
from core.fb2_processor import (
    copy_meta_dict,
    detect_source_format,
    iter_fb2_from_file,
    parse_metadata,
    repair_book_in_source,
    save_book_changes_to_source,
)

_SAMPLE_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)


def _create_docx(
    path: str,
    *,
    document_xml: str,
    core_xml: str = "",
    styles_xml: str = "",
    footnotes_xml: str = "",
    rels_xml: str = "",
    extra_files: dict[str, bytes] | None = None,
) -> str:
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("word/document.xml", document_xml.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)
        if core_xml:
            zf.writestr("docProps/core.xml", core_xml.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)
        if styles_xml:
            zf.writestr("word/styles.xml", styles_xml.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)
        if footnotes_xml:
            zf.writestr("word/footnotes.xml", footnotes_xml.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)
        if rels_xml:
            zf.writestr("word/_rels/document.xml.rels", rels_xml.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)
        for name, data in (extra_files or {}).items():
            zf.writestr(name, data, compress_type=zipfile.ZIP_DEFLATED)
    return path


class TestDocImporter(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def _make_sample_docx(self, filename: str = "sample.docx") -> str:
        core_xml = """<?xml version="1.0" encoding="UTF-8"?>
<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties"
  xmlns:dc="http://purl.org/dc/elements/1.1/">
  <dc:title>Рукопись романа</dc:title>
  <dc:creator>Иван Сергеевич Тургенев</dc:creator>
  <dc:description>Краткая аннотация рукописи.</dc:description>
  <dc:subject>prose</dc:subject>
  <dc:language>ru-RU</dc:language>
</cp:coreProperties>"""
        styles_xml = """<?xml version="1.0" encoding="UTF-8"?>
<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:style w:type="paragraph" w:styleId="H1Custom"><w:name w:val="heading 1"/></w:style>
</w:styles>"""
        footnotes_xml = """<?xml version="1.0" encoding="UTF-8"?>
<w:footnotes xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:footnote w:type="separator" w:id="0"><w:p><w:r><w:t>---</w:t></w:r></w:p></w:footnote>
  <w:footnote w:id="1"><w:p><w:r><w:t>Примечание автора в сноске.</w:t></w:r></w:p></w:footnote>
</w:footnotes>"""
        rels_xml = """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rIdImg1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="media/pic.png"/>
</Relationships>"""
        doc_xml = """<?xml version="1.0" encoding="UTF-8"?>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"
  xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"
  xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
  <w:body>
    <w:p><w:pPr><w:pStyle w:val="H1Custom"/></w:pPr><w:r><w:t>Глава 1. Начало</w:t></w:r></w:p>
    <w:p>
      <w:r><w:t>Обычный текст </w:t></w:r>
      <w:r><w:rPr><w:b/></w:rPr><w:t>жирный</w:t></w:r>
      <w:r><w:rPr><w:i/></w:rPr><w:t> курсив</w:t></w:r>
      <w:r><w:footnoteReference w:id="1"/></w:r>
    </w:p>
    <w:p><w:pPr><w:numPr><w:ilvl w:val="0"/></w:numPr></w:pPr><w:r><w:t>Элемент списка</w:t></w:r></w:p>
    <w:p><w:r><w:drawing><a:blip r:embed="rIdImg1"/></w:drawing></w:r></w:p>
    <w:tbl><w:tr><w:tc><w:p><w:r><w:t>Ячейка 1</w:t></w:r></w:p></w:tc></w:tr></w:tbl>
  </w:body>
</w:document>"""
        return _create_docx(
            os.path.join(self.tmp.name, filename),
            document_xml=doc_xml,
            core_xml=core_xml,
            styles_xml=styles_xml,
            footnotes_xml=footnotes_xml,
            rels_xml=rels_xml,
            extra_files={"word/media/pic.png": _SAMPLE_PNG},
        )

    def test_docx_import_metadata_structure_footnotes_images_and_writeback(self):
        docx_path = self._make_sample_docx()
        self.assertEqual(detect_source_format(docx_path), "DOCX")

        entries = list(iter_fb2_from_file(docx_path))
        self.assertEqual(len(entries), 1)
        fb2_bytes = entries[0][3]
        meta = parse_metadata(fb2_bytes)
        self.assertEqual(meta["title"], "Рукопись романа")
        self.assertEqual(meta["first"], "Иван")
        self.assertEqual(meta["mid"], "Сергеевич")
        self.assertEqual(meta["last"], "Тургенев")
        self.assertEqual(meta["lang"], "ru")
        self.assertIn("Краткая аннотация", meta["annotation"])
        self.assertIn("prose", meta["genres"])

        xml_str = fb2_bytes.decode("utf-8")
        self.assertIn("Глава 1. Начало", xml_str)
        self.assertIn("<strong>жирный</strong>", xml_str)
        self.assertIn("<emphasis> курсив</emphasis>", xml_str)
        self.assertIn("• Элемент списка", xml_str)
        self.assertIn("Ячейка 1", xml_str)
        self.assertIn('name="notes"', xml_str)
        self.assertIn("Примечание автора в сноске.", xml_str)
        root = ET.fromstring(fb2_bytes)
        self.assertTrue(any(el.tag.endswith("binary") for el in root.iter()))

        # Обратная запись метаданных в docProps/core.xml
        orig_meta = copy_meta_dict(meta)
        meta["title"] = "Отцы и дети"
        meta["annotation"] = "Обновлённое описание."
        save_book_changes_to_source({
            "path": docx_path,
            "display_name": "sample.docx",
            "meta": meta,
            "orig_meta": orig_meta,
        })
        meta_after = parse_metadata(docx_to_fb2_bytes(docx_path))
        self.assertEqual(meta_after["title"], "Отцы и дети")
        self.assertEqual(meta_after["annotation"], "Обновлённое описание.")

    def test_docx_xxe_rejected(self):
        xxe_doc = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE document [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>&xxe;</w:t></w:r></w:p></w:body></w:document>"""
        bad_path = _create_docx(os.path.join(self.tmp.name, "xxe.docx"), document_xml=xxe_doc)
        with self.assertRaises(DocImportError):
            docx_to_fb2_bytes(bad_path)

    def test_markdown_import_frontmatter_footnotes_images_and_writeback(self):
        img_path = os.path.join(self.tmp.name, "fig.png")
        with open(img_path, "wb") as fh:
            fh.write(_SAMPLE_PNG)

        md_path = os.path.join(self.tmp.name, "notes.md")
        md_content = """---
title: Заметки о Марсе
author: Рэй Брэдбери
series: Хроники
series_index: 2
lang: ru
genres: sf
description: Краткие заметки.
---

# Глава 1

Текст с **жирным**, *курсивом* и сноской[^1].

> Цитата из дневника

- Пункт 1
- Пункт 2

![Рис](fig.png)
![Escape](../outside.png)

| Код | Имя |
| --- | --- |
| A1 | Марс |

[^1]: Пояснение к первой сноске.
"""
        with open(md_path, "w", encoding="utf-8") as fh:
            fh.write(md_content)

        self.assertEqual(detect_source_format(md_path), "MD")
        fb2_bytes = md_to_fb2_bytes(md_path)
        meta = parse_metadata(fb2_bytes)
        self.assertEqual(meta["title"], "Заметки о Марсе")
        self.assertEqual(meta["first"], "Рэй")
        self.assertEqual(meta["last"], "Брэдбери")
        self.assertEqual(meta["series"], "Хроники")
        self.assertEqual(meta["num"], "2")
        self.assertIn("sf", meta["genres"])

        xml_str = fb2_bytes.decode("utf-8")
        self.assertIn("Глава 1", xml_str)
        self.assertIn("<strong>жирным</strong>", xml_str)
        self.assertIn("<emphasis>курсивом</emphasis>", xml_str)
        self.assertIn("Цитата из дневника", xml_str)
        self.assertIn("Пояснение к первой сноске.", xml_str)
        root = ET.fromstring(fb2_bytes)
        bins = [el for el in root.iter() if el.tag.endswith("binary")]
        self.assertEqual(len(bins), 1)  # только fig.png, path-traversal ../outside.png отклонён

        # Обратная запись в YAML frontmatter
        orig_meta = copy_meta_dict(meta)
        meta["title"] = "Марсианские хроники"
        meta["num"] = "3"
        save_book_changes_to_source({
            "path": md_path,
            "display_name": "notes.md",
            "meta": meta,
            "orig_meta": orig_meta,
        })
        meta_after = parse_metadata(md_to_fb2_bytes(md_path))
        self.assertEqual(meta_after["title"], "Марсианские хроники")
        self.assertEqual(meta_after["num"], "3")

    def test_txt_import_cp1251_chapters_and_guards(self):
        txt_path = os.path.join(self.tmp.name, "Антон Чехов - Вишнёвый сад.txt")
        txt_body = "Глава 1\n\nПервый абзац текста.\n\nГлава 2\n\nВторой абзац текста.\n"
        with open(txt_path, "wb") as fh:
            fh.write(txt_body.encode("windows-1251"))

        self.assertEqual(detect_source_format(txt_path), "TXT")
        fb2_bytes = txt_to_fb2_bytes(txt_path)
        meta = parse_metadata(fb2_bytes)
        self.assertEqual(meta["first"], "Антон")
        self.assertEqual(meta["last"], "Чехов")
        self.assertEqual(meta["title"], "Вишнёвый сад")
        xml_str = fb2_bytes.decode("utf-8")
        self.assertIn("Глава 1", xml_str)
        self.assertIn("Глава 2", xml_str)
        self.assertIn("Первый абзац текста.", xml_str)

        # TXT не поддерживает save-back и repair
        with self.assertRaises(RuntimeError):
            save_book_changes_to_source({"path": txt_path, "meta": meta})
        with self.assertRaises(RuntimeError):
            repair_book_in_source({"path": txt_path})

    def test_markdown_save_preserves_unknown_frontmatter_keys_and_escapes_special_chars(self):
        from ruamel.yaml import YAML

        from core.doc_importer import save_md_metadata_to_source

        md_path = os.path.join(self.tmp.name, "custom_fm.md")
        md_content = """---
title: Исходное название
author: Иван Иванов
slug: custom-book-slug
draft: false
custom_tags:
  - scifi
  - classic
nested:
  edition: "2nd: revised"
  rating: 5
---

# Глава 1

Текст книги.
"""
        with open(md_path, "w", encoding="utf-8") as fh:
            fh.write(md_content)

        tricky_title = 'Книга: "Тень" #1 [черновик]'
        tricky_anno = "Первая строка: с двоеточием # и 'кавычками'\nВторая строка: \"двойные\" [скобки]"
        save_md_metadata_to_source(
            md_path,
            {
                "title": tricky_title,
                "first": "Иван",
                "mid": "",
                "last": "Иванов",
                "series": "Цикл: Ночь",
                "num": "2",
                "lang": "ru",
                "genres": ["sf"],
                "annotation": tricky_anno,
            },
        )

        with open(md_path, encoding="utf-8") as fh:
            saved_text = fh.read()
        self.assertTrue(saved_text.startswith("---\n"))
        fm_block = saved_text.split("\n---\n", 1)[0][4:]

        yaml = YAML(typ="rt")
        parsed_fm = yaml.load(fm_block)
        # Неизвестные кастомные ключи и вложенные структуры сохранились
        self.assertEqual(parsed_fm["slug"], "custom-book-slug")
        self.assertIs(parsed_fm["draft"], False)
        self.assertEqual(list(parsed_fm["custom_tags"]), ["scifi", "classic"])
        self.assertEqual(parsed_fm["nested"]["edition"], "2nd: revised")
        self.assertEqual(parsed_fm["nested"]["rating"], 5)
        # Обновлённые поля с переносами и спецсимволами корректно экранированы
        self.assertEqual(parsed_fm["title"], tricky_title)
        self.assertEqual(parsed_fm["description"], tricky_anno)

        # Round-trip через md_to_fb2_bytes
        meta_after = parse_metadata(md_to_fb2_bytes(md_path))
        self.assertEqual(meta_after["title"], tricky_title)
        self.assertEqual(meta_after["series"], "Цикл: Ночь")
        self.assertIn("Первая строка: с двоеточием", meta_after["annotation"])
        self.assertIn("Вторая строка:", meta_after["annotation"])


    def test_markdown_total_embedded_images_limit(self):
        from unittest.mock import patch

        for idx in range(3):
            with open(os.path.join(self.tmp.name, f"pic{idx}.png"), "wb") as fh:
                fh.write(_SAMPLE_PNG)

        md_path = os.path.join(self.tmp.name, "many_imgs.md")
        with open(md_path, "w", encoding="utf-8") as fh:
            fh.write("# Книга\n\n![1](pic0.png)\n\n![2](pic1.png)\n\n![3](pic2.png)\n")

        limit_two = len(_SAMPLE_PNG) * 2 + 5
        with patch("core.doc_importer._MAX_MD_TOTAL_IMAGES_BYTES", limit_two):
            fb2_bytes = md_to_fb2_bytes(md_path)
        root = ET.fromstring(fb2_bytes)
        bins = [el for el in root.iter() if el.tag.endswith("binary")]
        self.assertEqual(len(bins), 2)


    def test_decode_text_bytes_koi8r_damaged_utf8_and_bomless_utf16(self):
        from core.doc_importer import _decode_text_bytes, _infer_author_title_from_filename

        # 1. KOI8-R без объявления кодировки (не должен ложно декодироваться как windows-1251)
        sample_ru = "Война и мир - роман-эпопея Льва Николаевича Толстого о событиях эпохи."
        self.assertEqual(_decode_text_bytes(sample_ru.encode("koi8-r")), sample_ru)
        self.assertEqual(_decode_text_bytes(sample_ru.encode("windows-1251")), sample_ru)

        # 2. UTF-8 с единичным битым байтом -> декодируется как UTF-8 с replacement вместо кракозябр cp1251
        damaged_utf8 = "Глава первая: Война и мир ".encode() + b"\xff" + " продолжение текста.".encode()
        decoded_damaged = _decode_text_bytes(damaged_utf8)
        self.assertIn("Глава первая: Война и мир", decoded_damaged)
        self.assertIn("продолжение текста.", decoded_damaged)
        self.assertIn("\ufffd", decoded_damaged)

        # 3. BOM-less UTF-16LE и UTF-16BE для .txt/.md
        self.assertEqual(_decode_text_bytes(sample_ru.encode("utf-16-le")), sample_ru)
        self.assertEqual(_decode_text_bytes(sample_ru.encode("utf-16-be")), sample_ru)
        ascii_sample = "Chapter 1\nHello world from plain text!"
        self.assertEqual(_decode_text_bytes(ascii_sample.encode("utf-16-le")), ascii_sample)
        self.assertEqual(_decode_text_bytes(ascii_sample.encode("utf-16-be")), ascii_sample)

        # 4. Отсечение составного расширения .mobi.prc
        authors, title = _infer_author_title_from_filename("/books/Author - Book.mobi.prc")
        self.assertEqual(title, "Book")
        self.assertEqual(authors[0][2], "Author")


if __name__ == "__main__":
    unittest.main()
