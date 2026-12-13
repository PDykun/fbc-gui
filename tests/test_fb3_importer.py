"""Модульные тесты встроенного импортёра FB3 -> FB2 XML (core/fb3_importer.py)."""

import base64
import io
import os
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile
from unittest import mock

from core import fb3_importer
from core.fb2.common import FB2_NS, HAS_PIL, XLINK_NS, Image
from core.fb2.metadata import parse_metadata
from core.fb3_importer import (
    Fb3DrmError,
    Fb3Error,
    fb3_bytes_to_fb2_bytes,
    fb3_file_to_fb2_bytes,
)


def _make_png_bytes(width: int = 8, height: int = 8) -> bytes:
    if HAS_PIL and Image is not None:
        buf = io.BytesIO()
        img = Image.new("RGBA", (width, height), (20, 80, 160, 255))
        img.save(buf, format="PNG")
        return buf.getvalue()
    return base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4z8AAAAMBAQAY3Y2wAAAAAElFTkSuQmCC"
    )


def _make_jpeg_bytes(width: int = 8, height: int = 8, color=(200, 100, 50)) -> bytes:
    if HAS_PIL and Image is not None:
        buf = io.BytesIO()
        img = Image.new("RGB", (width, height), color)
        img.save(buf, format="JPEG")
        return buf.getvalue()
    return _make_png_bytes(width, height)


def _make_webp_bytes(width: int = 8, height: int = 8) -> bytes:
    if HAS_PIL and Image is not None:
        buf = io.BytesIO()
        img = Image.new("RGBA", (width, height), (10, 120, 220, 180))
        img.save(buf, format="WEBP")
        return buf.getvalue()
    return _make_png_bytes(width, height)


def _build_zip_bytes(entries: dict[str, bytes | str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            raw = data.encode("utf-8") if isinstance(data, str) else data
            zf.writestr(name, raw)
    return buf.getvalue()


def _tag(name: str) -> str:
    return f"{{{FB2_NS}}}{name}"


class TestFb3Importer(unittest.TestCase):
    def test_full_fb3_metadata_cover_body_notes_and_images(self):
        cover_jpg = _make_jpeg_bytes(12, 16)
        inline_webp = _make_webp_bytes(10, 10)

        root_rels = """<?xml version="1.0" encoding="utf-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rIdDesc"
    Type="http://www.fictionbook.org/FictionBook3/relationships/Book"
    Target="fb3/description.xml"/>
  <Relationship Id="rIdThumb"
    Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/thumbnail"
    Target="fb3/img/cover.jpg"/>
</Relationships>"""

        desc_rels = """<?xml version="1.0" encoding="utf-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rIdBody"
    Type="http://www.fictionbook.org/FictionBook3/relationships/body"
    Target="body.xml"/>
</Relationships>"""

        body_rels = """<?xml version="1.0" encoding="utf-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="img1"
    Type="http://www.fictionbook.org/FictionBook3/relationships/image"
    Target="img/pic1.webp"/>
  <Relationship Id="ext1"
    Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink"
    Target="https://example.org/ref"
    TargetMode="External"/>
</Relationships>"""

        desc_xml = """<?xml version="1.0" encoding="utf-8"?>
<fb3-description xmlns="http://www.fictionbook.org/FictionBook3/description" id="fb3-doc-42">
  <title>
    <main>Звёздный путь</main>
    <sub>Хроники</sub>
  </title>
  <fb3-relations>
    <subject id="au1" link="author">
      <first-name>Иван</first-name>
      <middle-name>Сергеевич</middle-name>
      <last-name>Петров</last-name>
    </subject>
    <subject id="tr1" link="translator">
      <title><main>Анна Смирнова</main></title>
    </subject>
  </fb3-relations>
  <fb3-classification>
    <subject>sf_space</subject>
    <subject>Киберпанк</subject>
  </fb3-classification>
  <lang>ru-RU</lang>
  <written><lang>en</lang></written>
  <sequence name="Галактика" number="3"/>
  <annotation>
    <p>Первая строка аннотации.</p>
    <p>Вторая строка аннотации.</p>
  </annotation>
  <paper-publish-info>
    <publisher>Эксмо</publisher>
    <city>Москва</city>
    <year>2025</year>
    <isbn>978-5-04-123456-7</isbn>
  </paper-publish-info>
</fb3-description>"""

        body_xml = """<?xml version="1.0" encoding="utf-8"?>
<fb3-body xmlns="http://www.fictionbook.org/FictionBook3/body">
  <epigraph>
    <p>Через тернии к звёздам.</p>
    <text-author>Сенека</text-author>
  </epigraph>
  <section id="ch1">
    <title><p>Глава 1</p></title>
    <subtitle>Начало</subtitle>
    <p>Обычный <strong>жирный</strong> и <emphasis>курсив</emphasis> текст<note href="#n1">[1]</note>.</p>
    <p>Ссылочный <a href="ext1">источник</a> и картинка <img src="img1"/>.</p>
    <blockquote>
      <p>Цитата из дневника.</p>
      <text-author>Капитан</text-author>
    </blockquote>
    <poem>
      <stanza>
        <v>Стихотворная строка раз</v>
        <v>Стихотворная строка два</v>
      </stanza>
      <text-author>Поэт</text-author>
    </poem>
    <ul>
      <li>Пункт А</li>
      <li>Пункт Б</li>
    </ul>
    <ol>
      <li>Шаг первый</li>
    </ol>
    <table>
      <tr><th colspan="2" align="center">Заголовок</th></tr>
      <tr><td>Ячейка 1</td><td>Ячейка 2</td></tr>
    </table>
    <br/>
    <section id="ch1_1">
      <title><p>Подглава 1.1</p></title>
      <p>Текст подглавы.</p>
    </section>
  </section>
  <notes>
    <notebody id="n1">
      <title><p>1</p></title>
      <p>Текст примечания.</p>
    </notebody>
  </notes>
</fb3-body>"""

        fb3_data = _build_zip_bytes(
            {
                "[Content_Types].xml": "<Types/>",
                "_rels/.rels": root_rels,
                "fb3/description.xml": desc_xml,
                "fb3/_rels/description.xml.rels": desc_rels,
                "fb3/body.xml": body_xml,
                "fb3/_rels/body.xml.rels": body_rels,
                "fb3/img/cover.jpg": cover_jpg,
                "fb3/img/pic1.webp": inline_webp,
            }
        )

        fb2_bytes = fb3_bytes_to_fb2_bytes(fb3_data, source_name="test.fb3")
        root = ET.fromstring(fb2_bytes)

        meta = parse_metadata(fb2_bytes, root=root)
        self.assertEqual(meta["title"], "Звёздный путь: Хроники")
        self.assertEqual(meta["first"], "Иван")
        self.assertEqual(meta["mid"], "Сергеевич")
        self.assertEqual(meta["last"], "Петров")
        self.assertEqual(meta["translator_first"], "Анна")
        self.assertEqual(meta["translator_last"], "Смирнова")
        self.assertEqual(meta["series"], "Галактика")
        self.assertEqual(meta["num"], "3")
        self.assertEqual(meta["lang"], "ru")
        self.assertIn("sf_space", meta["genres"])
        self.assertIn("sf_cyberpunk", meta["genres"])
        self.assertIn("Первая строка аннотации.", meta["annotation"])
        self.assertEqual(meta["publisher"], "Эксмо")
        self.assertEqual(meta["isbn"], "978-5-04-123456-7")
        self.assertIsNotNone(root.find(f".//{_tag('coverpage')}/{_tag('image')}"))

        self.assertEqual(root.findtext(f".//{_tag('src-lang')}"), "en")
        self.assertEqual(root.findtext(f".//{_tag('document-info')}/{_tag('id')}"), "fb3-doc-42")

        bodies = root.findall(_tag("body"))
        self.assertEqual(len(bodies), 2)
        main_body, notes_body = bodies[0], bodies[1]
        self.assertEqual(notes_body.attrib.get("name"), "notes")

        self.assertIsNotNone(main_body.find(_tag("epigraph")))
        ch1 = main_body.find(_tag("section"))
        self.assertIsNotNone(ch1)
        self.assertEqual(ch1.attrib.get("id"), "ch1")
        self.assertIsNotNone(ch1.find(_tag("cite")))
        self.assertIsNotNone(ch1.find(_tag("poem")))
        tbl = ch1.find(_tag("table"))
        self.assertIsNotNone(tbl)
        th = tbl.find(f".//{_tag('th')}")
        self.assertIsNotNone(th)
        self.assertEqual(th.attrib.get("colspan"), "2")
        self.assertEqual(th.attrib.get("align"), "center")

        all_p_texts = ["".join(p.itertext()) for p in ch1.findall(_tag("p"))]
        self.assertIn("• Пункт А", all_p_texts)
        self.assertIn("1. Шаг первый", all_p_texts)

        sub_sec = ch1.find(_tag("section"))
        self.assertIsNotNone(sub_sec)
        self.assertEqual(sub_sec.attrib.get("id"), "ch1_1")

        href_attr = f"{{{XLINK_NS}}}href"
        links = list(ch1.iter(_tag("a")))
        note_links = [a for a in links if a.attrib.get("type") == "note"]
        ext_links = [a for a in links if a.attrib.get(href_attr) == "https://example.org/ref"]
        self.assertEqual(len(note_links), 1)
        self.assertEqual(note_links[0].attrib.get(href_attr), "#n1")
        self.assertEqual(len(ext_links), 1)

        note_sec = notes_body.find(_tag("section"))
        self.assertIsNotNone(note_sec)
        self.assertEqual(note_sec.attrib.get("id"), "n1")
        self.assertIn("Текст примечания.", "".join(note_sec.itertext()))

        binaries = {
            b.attrib["id"]: (b.attrib["content-type"], base64.b64decode(b.text or ""))
            for b in root.findall(_tag("binary"))
        }
        self.assertGreaterEqual(len(binaries), 2)
        if HAS_PIL:
            for mime, _raw in binaries.values():
                self.assertIn(mime, ("image/jpeg", "image/png"))

    def test_non_standard_opc_paths_and_filename_fallback(self):
        desc_target = "/".join(["", "custom", "meta.xml"])
        body_target = "/".join(["", "content", "text.xml"])
        thumb_target = "/".join(["", "media", "thumb.png"])
        root_rels = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f'<Relationship Id="r1" Type="http://www.fictionbook.org/FictionBook3/relationships/Book" Target="{desc_target}"/>'
            "</Relationships>"
        )

        meta_rels = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f'<Relationship Id="r2" Type="http://www.fictionbook.org/FictionBook3/relationships/body" Target="{body_target}"/>'
            f'<Relationship Id="r3" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/thumbnail" Target="{thumb_target}"/>'
            "</Relationships>"
        )

        fb3_data = _build_zip_bytes(
            {
                "_rels/.rels": root_rels,
                "custom/meta.xml": "<fb3-description><lang>en</lang></fb3-description>",
                "custom/_rels/meta.xml.rels": meta_rels,
                "content/text.xml": "<fb3-body><p>Hello world</p></fb3-body>",
                "media/thumb.png": _make_png_bytes(6, 6),
            }
        )

        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "Jane Doe - Deep Space.fb3")
            with open(path, "wb") as fh:
                fh.write(fb3_data)
            fb2_bytes = fb3_file_to_fb2_bytes(path)

        root = ET.fromstring(fb2_bytes)
        meta = parse_metadata(fb2_bytes, root=root)
        self.assertEqual(meta["title"], "Deep Space")
        self.assertEqual(meta["first"], "Jane")
        self.assertEqual(meta["last"], "Doe")
        self.assertEqual(meta["lang"], "en")
        self.assertIsNotNone(root.find(f".//{_tag('coverpage')}/{_tag('image')}"))
        self.assertIn("Hello world", "".join(root.find(_tag("body")).itertext()))

    def test_invalid_archive_and_zip_budget_limit(self):
        with self.assertRaises(Fb3Error):
            fb3_bytes_to_fb2_bytes(b"")
        with self.assertRaises(Fb3Error):
            fb3_bytes_to_fb2_bytes(b"not a zip archive")
        with self.assertRaises(Fb3Error):
            fb3_bytes_to_fb2_bytes(_build_zip_bytes({"readme.txt": "no fb3 parts"}))

        big_body = "<fb3-body><section><p>" + ("A" * 5000) + "</p></section></fb3-body>"
        fb3_data = _build_zip_bytes(
            {
                "fb3/description.xml": "<fb3-description><title><main>Big</main></title></fb3-description>",
                "fb3/body.xml": big_body,
            }
        )
        with mock.patch.object(fb3_importer, "_MAX_TOTAL_UNCOMPRESSED_BYTES", 512):
            with self.assertRaises(Fb3Error):
                fb3_bytes_to_fb2_bytes(fb3_data)

    def test_protected_archive_raises_drm_error(self):
        fb3_enc_meta = _build_zip_bytes(
            {
                "fb3/drm.xml": "<drm/>",
                "fb3/description.xml": "<fb3-description><title><main>DRM</main></title></fb3-description>",
                "fb3/body.xml": "<fb3-body><p>Text</p></fb3-body>",
            }
        )
        with self.assertRaises(Fb3DrmError):
            fb3_bytes_to_fb2_bytes(fb3_enc_meta)

        valid_fb3 = _build_zip_bytes(
            {
                "fb3/description.xml": "<fb3-description><title><main>T</main></title></fb3-description>",
                "fb3/body.xml": "<fb3-body><p>Body</p></fb3-body>",
            }
        )
        with zipfile.ZipFile(io.BytesIO(valid_fb3), "r") as zf:
            infos = zf.infolist()
            infos[0].flag_bits |= 0x1
            with mock.patch.object(zf, "infolist", return_value=infos):
                with self.assertRaises(Fb3DrmError):
                    fb3_importer._convert_fb3_zip(zf)

    def test_unsafe_xml_and_outside_rel_target(self):
        prolog = "<!" + "DOCTYPE fb3 [ <!" + 'ENTITY custom "blocked"> ]>'
        unsafe_desc = (
            '<?xml version="1.0" encoding="utf-8"?>'
            + prolog
            + "<fb3-description><title><main>&custom;</main></title></fb3-description>"
        )
        fb3_unsafe = _build_zip_bytes(
            {
                "fb3/description.xml": unsafe_desc,
                "fb3/body.xml": "<fb3-body><p>Ok</p></fb3-body>",
            }
        )
        with self.assertRaises(Fb3Error):
            fb3_bytes_to_fb2_bytes(fb3_unsafe)

        dotdot = chr(46) * 2
        parent_target = f"{dotdot}/{dotdot}/outside/img.jpg"
        body_rels = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f'<Relationship Id="bad" Type="http://example.org/image" Target="{parent_target}"/>'
            "</Relationships>"
        )
        fb3_outside = _build_zip_bytes(
            {
                "fb3/description.xml": "<fb3-description><title><main>Safe</main></title></fb3-description>",
                "fb3/body.xml": '<fb3-body><section><p>Text <img src="bad"/></p></section></fb3-body>',
                "fb3/_rels/body.xml.rels": body_rels,
            }
        )
        fb2_bytes = fb3_bytes_to_fb2_bytes(fb3_outside)
        root = ET.fromstring(fb2_bytes)
        self.assertEqual(len(root.findall(_tag("binary"))), 0)
        self.assertIn("Text", "".join(root.find(_tag("body")).itertext()))


if __name__ == "__main__":
    unittest.main()
