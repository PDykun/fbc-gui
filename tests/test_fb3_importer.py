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
    extract_fb3_metadata_and_cover,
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


class TestFb3Integration(unittest.TestCase):
    @staticmethod
    def _sample_fb3_bytes(title: str = "Тест FB3") -> bytes:
        return _build_zip_bytes(
            {
                "[Content_Types].xml": "<Types/>",
                "fb3/description.xml": (
                    '<?xml version="1.0" encoding="utf-8"?>'
                    '<fb3-description xmlns="http://www.fictionbook.org/FictionBook3/description">'
                    f"<title><main>{title}</main></title>"
                    "<lang>ru</lang>"
                    "</fb3-description>"
                ),
                "fb3/body.xml": (
                    '<?xml version="1.0" encoding="utf-8"?>'
                    '<fb3-body xmlns="http://www.fictionbook.org/FictionBook3/body">'
                    "<section><title><p>Глава 1</p></title><p>Привет, мир!</p></section>"
                    "</fb3-body>"
                ),
            }
        )

    def test_xml_io_direct_and_zipped_fb3(self):
        from core.fb2.metadata import save_book_changes_to_source
        from core.fb2.xml_io import (
            SUPPORTED_BOOK_EXTENSIONS,
            detect_source_format,
            iter_fb2_from_file,
            load_book_xml,
        )

        self.assertIn(".fb3", SUPPORTED_BOOK_EXTENSIONS)
        self.assertEqual(detect_source_format("/tmp/book.fb3"), "FB3")
        self.assertEqual(detect_source_format("/tmp/pack.zip", archive_entry="inner/book.fb3"), "FB3")

        fb3_raw = self._sample_fb3_bytes("Интеграция FB3")
        drm_fb3 = _build_zip_bytes(
            {
                "fb3/drm.xml": "<drm/>",
                "fb3/description.xml": "<fb3-description><title><main>DRM</main></title></fb3-description>",
                "fb3/body.xml": "<fb3-body><p>Hidden</p></fb3-body>",
            }
        )

        with tempfile.TemporaryDirectory() as td:
            fb3_path = os.path.join(td, "sample.fb3")
            with open(fb3_path, "wb") as fh:
                fh.write(fb3_raw)

            items = list(iter_fb2_from_file(fb3_path))
            self.assertEqual(len(items), 1)
            _src_key, entry_name, _disp_name, xml_bytes = items[0]
            self.assertIsNone(entry_name)
            meta = parse_metadata(xml_bytes)
            self.assertEqual(meta["title"], "Интеграция FB3")

            loaded = load_book_xml(fb3_path)
            self.assertEqual(parse_metadata(loaded)["title"], "Интеграция FB3")

            saved_path, saved_updates = save_book_changes_to_source(
                {"path": fb3_path, "meta": {"title": "Новое название"}},
                mutate=False,
                return_updates=True,
            )
            self.assertEqual(saved_path, fb3_path)
            self.assertEqual(saved_updates["orig_meta"]["title"], "Новое название")
            self.assertEqual(parse_metadata(load_book_xml(fb3_path))["title"], "Новое название")

            zip_path = os.path.join(td, "bundle.fb3.zip")
            with open(zip_path, "wb") as fh:
                fh.write(_build_zip_bytes({"books/sample.fb3": fb3_raw}))

            z_items = list(iter_fb2_from_file(zip_path))
            self.assertEqual(len(z_items), 1)
            _z_src, z_entry, _z_disp, z_xml = z_items[0]
            self.assertEqual(z_entry, "books/sample.fb3")
            self.assertEqual(parse_metadata(z_xml)["title"], "Интеграция FB3")

            z_loaded = load_book_xml(zip_path, archive_entry="books/sample.fb3")
            self.assertEqual(parse_metadata(z_loaded)["title"], "Интеграция FB3")

            drm_path = os.path.join(td, "locked.fb3")
            with open(drm_path, "wb") as fh:
                fh.write(drm_fb3)
            with self.assertRaises(Fb3DrmError):
                list(iter_fb2_from_file(drm_path))

    def test_watch_ipc_fs_and_lan_http_fb3_support(self):
        from core.fs_utils import split_ebook_ext
        from core.lan_http_utils import _extract_display_ext, guess_ebook_mime
        from core.watch_rules import WATCH_SUPPORTED_EXTS, is_file_readable_and_ready
        from core.workers.ipc_manager import SingleInstanceManager

        self.assertIn(".fb3", WATCH_SUPPORTED_EXTS)
        self.assertIn(".fb3", SingleInstanceManager._ALLOWED_IPC_EXTENSIONS)
        self.assertEqual(split_ebook_ext("novel.fb3.zip"), ("novel", ".fb3.zip"))
        self.assertEqual(guess_ebook_mime("novel.fb3"), "application/fb3+zip")
        self.assertEqual(guess_ebook_mime("novel.fb3.zip"), "application/fb3+zip")
        self.assertEqual(_extract_display_ext("novel.fb3.zip"), "FB3.ZIP")

        with tempfile.TemporaryDirectory() as td:
            good_path = os.path.join(td, "good.fb3")
            with open(good_path, "wb") as fh:
                fh.write(self._sample_fb3_bytes())
            self.assertTrue(is_file_readable_and_ready(good_path))

            bad_path = os.path.join(td, "broken.fb3")
            with open(bad_path, "wb") as fh:
                fh.write(b"not a valid zip")
            self.assertFalse(is_file_readable_and_ready(bad_path))

    def test_fb3_and_fb3_zip_readonly_guards_preserve_source_bytes(self):
        from core.fb2.cleaner_io import save_cleaned_xml_to_source
        from core.fb2.diagnostics import repair_book_in_source
        from core.fb2.metadata import save_book_changes_to_source
        from core.fb2.xml_io import detect_source_format
        from core.mtp.models import normalize_book_match_key

        self.assertEqual(detect_source_format("/tmp/book.fb3.zip"), "FB3")
        self.assertEqual(detect_source_format("/tmp/BOOK.FB3"), "FB3")
        self.assertEqual(detect_source_format("/tmp/BOOK.FB3.ZIP"), "FB3")
        self.assertEqual(normalize_book_match_key("Author - Novel.fb3.zip"), "author - novel")

        fb3_raw = self._sample_fb3_bytes("Защита от записи")
        fb3_zip_raw = _build_zip_bytes({"inner/book.fb3": fb3_raw})
        dummy_fb2 = b'<?xml version="1.0" encoding="utf-8"?><FictionBook><description/><body/></FictionBook>'

        with tempfile.TemporaryDirectory() as td:
            fb3_path = os.path.join(td, "readonly.fb3")
            fb3_zip_path = os.path.join(td, "readonly.fb3.zip")
            generic_zip_path = os.path.join(td, "pack.zip")
            with open(fb3_path, "wb") as fh:
                fh.write(fb3_raw)
            with open(fb3_zip_path, "wb") as fh:
                fh.write(fb3_zip_raw)
            with open(generic_zip_path, "wb") as fh:
                fh.write(fb3_zip_raw)

            archive_cases = [
                {"path": fb3_zip_path, "archive_entry": "inner/book.fb3", "source_format": "FB3", "meta": {"title": "New"}},
                {"path": fb3_zip_path, "archive_entry": None, "meta": {"title": "New"}},
                {"path": generic_zip_path, "archive_entry": "inner/book.fb3", "meta": {"title": "New"}},
            ]
            for item in archive_cases:
                with self.assertRaises(RuntimeError):
                    save_book_changes_to_source(dict(item), mutate=False)
            all_cases = [
                {"path": fb3_path, "archive_entry": None, "source_format": "FB3", "meta": {"title": "New"}},
                *archive_cases,
            ]
            for item in all_cases:
                with self.assertRaises(RuntimeError):
                    repair_book_in_source(dict(item), mutate=False)
                with self.assertRaises(RuntimeError):
                    save_cleaned_xml_to_source(dict(item), dummy_fb2, mutate=False)

            with open(fb3_path, "rb") as fh:
                self.assertEqual(fh.read(), fb3_raw)
            with open(fb3_zip_path, "rb") as fh:
                self.assertEqual(fh.read(), fb3_zip_raw)
            with open(generic_zip_path, "rb") as fh:
                self.assertEqual(fh.read(), fb3_zip_raw)

    def test_edge_cases_uppercase_body_only_and_description_only(self):
        from core.fb2.xml_io import collect_book_paths, iter_fb2_from_file

        body_only_fb3 = _build_zip_bytes(
            {
                "fb3/body.xml": (
                    '<?xml version="1.0" encoding="utf-8"?>'
                    '<fb3-body xmlns="http://www.fictionbook.org/FictionBook3/body">'
                    "<section><p>Текст без description.xml</p></section>"
                    "</fb3-body>"
                )
            }
        )
        fb2_body_only = fb3_bytes_to_fb2_bytes(body_only_fb3, source_name="Иван Петров - Без описания.FB3")
        meta_bo = parse_metadata(fb2_body_only)
        self.assertEqual(meta_bo["title"], "Без описания")
        self.assertEqual(meta_bo["last"], "Петров")

        desc_only_fb3 = _build_zip_bytes(
            {
                "fb3/description.xml": (
                    '<?xml version="1.0" encoding="utf-8"?>'
                    '<fb3-description xmlns="http://www.fictionbook.org/FictionBook3/description">'
                    "<title><main>Только метаданные</main></title>"
                    "<lang>ru</lang>"
                    "</fb3-description>"
                )
            }
        )
        fb2_desc_only = fb3_bytes_to_fb2_bytes(desc_only_fb3)
        root_do = ET.fromstring(fb2_desc_only)
        self.assertEqual(parse_metadata(fb2_desc_only, root=root_do)["title"], "Только метаданные")
        self.assertIsNotNone(root_do.find(f"{_tag('body')}/{_tag('section')}"))

        with tempfile.TemporaryDirectory() as td:
            upper_fb3 = os.path.join(td, "UPPER_BOOK.FB3")
            upper_zip = os.path.join(td, "UPPER_WRAP.FB3.ZIP")
            with open(upper_fb3, "wb") as fh:
                fh.write(self._sample_fb3_bytes("Верхний регистр"))
            with open(upper_zip, "wb") as fh:
                fh.write(_build_zip_bytes({"INNER.FB3": self._sample_fb3_bytes("Архив верхний регистр")}))

            collected = collect_book_paths([td])
            self.assertEqual(len(collected), 2)
            titles = []
            for fp in collected:
                for _sk, _ae, _dn, xml_bytes in iter_fb2_from_file(fp):
                    titles.append(parse_metadata(xml_bytes)["title"])
            self.assertCountEqual(titles, ["Верхний регистр", "Архив верхний регистр"])

    def test_e2e_import_worker_inspector_organizer_and_online_download_chain(self):
        from core.fb2.diagnostics import inspect_fb2
        from core.fb2.organizer import execute_organize_fb2_plan, plan_organize_fb2_files
        from core.fb2.xml_io import extract_cover_from_fb2, iter_fb2_from_file
        from core.online_libraries.downloader import OnlineLibraryDownloadManager
        from core.online_libraries.models import LibrarySourceConfig, RemoteBook
        from core.queue_models import CleanerRulesPaths, CleanTargetAction, InspectorCleanRequest
        from core.queue_services import run_inspector_clean_pipeline
        from core.workers.import_workers import FileImportWorker

        cover_jpg = _make_jpeg_bytes(16, 20)
        rich_fb3 = _build_zip_bytes(
            {
                "[Content_Types].xml": "<Types/>",
                "_rels/.rels": (
                    '<?xml version="1.0" encoding="utf-8"?>'
                    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                    '<Relationship Id="r1" Type="http://www.fictionbook.org/FictionBook3/relationships/Book" Target="fb3/description.xml"/>'
                    '<Relationship Id="r2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/thumbnail" Target="fb3/cover.jpg"/>'
                    "</Relationships>"
                ),
                "fb3/description.xml": (
                    '<?xml version="1.0" encoding="utf-8"?>'
                    '<fb3-description xmlns="http://www.fictionbook.org/FictionBook3/description">'
                    "<title><main>Сквозной тест</main></title>"
                    '<fb3-relations><subject link="author"><first-name>Анна</first-name><last-name>Ковалева</last-name></subject></fb3-relations>'
                    '<sequence name="Тестовая серия" number="2"/>'
                    "<lang>ru</lang>"
                    "</fb3-description>"
                ),
                "fb3/body.xml": (
                    '<?xml version="1.0" encoding="utf-8"?>'
                    '<fb3-body xmlns="http://www.fictionbook.org/FictionBook3/body">'
                    "<section><title><p>Глава 1</p></title><p>Основной текст книги.</p></section>"
                    "</fb3-body>"
                ),
                "fb3/cover.jpg": cover_jpg,
            }
        )
        drm_fb3 = _build_zip_bytes(
            {
                "fb3/drm.xml": "<drm/>",
                "fb3/description.xml": "<fb3-description><title><main>DRM</main></title></fb3-description>",
                "fb3/body.xml": "<fb3-body><p>Hidden</p></fb3-body>",
            }
        )

        with tempfile.TemporaryDirectory() as td:
            fb3_path = os.path.join(td, "book.fb3")
            fb3_zip_path = os.path.join(td, "book.fb3.zip")
            drm_path = os.path.join(td, "drm.fb3")
            broken_path = os.path.join(td, "broken.fb3")
            with open(fb3_path, "wb") as fh:
                fh.write(rich_fb3)
            with open(fb3_zip_path, "wb") as fh:
                fh.write(_build_zip_bytes({"inside.fb3": rich_fb3}))
            with open(drm_path, "wb") as fh:
                fh.write(drm_fb3)
            with open(broken_path, "wb") as fh:
                fh.write(b"corrupt")

            worker = FileImportWorker([fb3_path, fb3_zip_path, drm_path, broken_path])
            captured: list[tuple] = []
            worker.finished_import.connect(lambda imp, canc, skip: captured.append((imp, canc, skip)))
            worker.run()
            self.assertEqual(len(captured), 1)
            imported, cancelled, skipped = captured[0]
            self.assertFalse(cancelled)
            self.assertEqual(len(imported), 2)
            self.assertTrue(all(it["source_format"] == "FB3" for it in imported))
            self.assertTrue(all(it["meta"]["title"] == "Сквозной тест" for it in imported))
            self.assertTrue(all(bool(it["cover_bytes"]) for it in imported))
            skipped_by_name = {s["name"]: s["reason"] for s in skipped}
            self.assertEqual(skipped_by_name.get("drm.fb3"), "drm")
            self.assertEqual(skipped_by_name.get("broken.fb3"), "parse_error")

            first_entry = imported[0]
            xml_bytes = list(iter_fb2_from_file(fb3_path))[0][3]
            report = inspect_fb2(xml_bytes, meta=first_entry["meta"], cover_bytes=first_entry["cover_bytes"])
            self.assertEqual(report["chapter_count"], 1)
            self.assertTrue(report["xml_valid_strict"])

            export_fb2_path = os.path.join(td, "exported.fb2")
            clean_res = run_inspector_clean_pipeline(
                first_entry,
                InspectorCleanRequest(
                    item_id="fb3_e2e",
                    action=CleanTargetAction.EXPORT_FB2,
                    export_dest=export_fb2_path,
                ),
                rules_paths=CleanerRulesPaths(bundled_path=None, user_path=None),
            )
            self.assertEqual(clean_res["action"], "export_fb2")
            self.assertTrue(os.path.isfile(export_fb2_path))

            org_root = os.path.join(td, "organized")
            plan = plan_organize_fb2_files(imported, org_root)
            self.assertEqual(len(plan), 2)
            org_exts = {os.path.basename(p["dst_path"]).lower().endswith(".fb3.zip") for p in plan}
            self.assertEqual(org_exts, {True, False})
            count, errs, _pmap = execute_organize_fb2_plan(plan, copy_mode=True, dest_root=org_root)
            self.assertEqual(count, 2)
            self.assertEqual(errs, [])

            dl_dir = os.path.join(td, "downloads")
            source = LibrarySourceConfig(
                source_id="lr_e2e",
                provider_type="litres",
                name="LitRes E2E",
                url="https://example.test",
                format_priority=("fb3", "fb2"),
            )
            book_native = RemoteBook(
                source_id="lr_e2e",
                remote_id="b1",
                title="Сквозной тест",
                authors=("Анна Ковалева",),
                available_formats=("fb3",),
                download_urls={"fb3": "https://api.example.test/download/b1.fb3"},
            )
            book_wrapped = RemoteBook(
                source_id="lr_e2e",
                remote_id="b2",
                title="Сквозной тест в ZIP",
                authors=("Анна Ковалева",),
                available_formats=("fb3",),
                download_urls={"fb3": "https://api.example.test/download/b2.fb3.zip"},
            )
            wrapped_fb3 = _build_zip_bytes({"book.fb3": rich_fb3})

            class _FakeProvider:
                def __init__(self, src):
                    self.source = src

                def select_best_format(self, _book, preferred_formats=None):
                    return "fb3"

                def download_book(self, book, dest_path, **_kwargs):
                    payload = wrapped_fb3 if book.remote_id == "b2" else rich_fb3
                    with open(dest_path, "wb") as out_f:
                        out_f.write(payload)
                    return dest_path, "fb3"

            mgr = OnlineLibraryDownloadManager(
                _FakeProvider(source),
                catalog_index=None,
                storage_root=dl_dir,
                max_workers=1,
                min_request_interval=0.0,
            )
            dl_summary = mgr.download_books([book_native, book_wrapped])
            self.assertEqual(dl_summary.downloaded, 2)
            self.assertEqual(dl_summary.failed, 0)
            for task in dl_summary.tasks:
                self.assertEqual(task.status, "done", task.error)
                self.assertTrue(task.local_path.lower().endswith(".fb3"))
                dl_items = list(iter_fb2_from_file(task.local_path))
                self.assertEqual(len(dl_items), 1)
                dl_xml = dl_items[0][3]
                self.assertEqual(parse_metadata(dl_xml)["title"], "Сквозной тест")
                dl_cov, _dl_mime = extract_cover_from_fb2(dl_xml)
                self.assertIsNotNone(dl_cov)

    def test_rich_fb3_elements_styles_markers_links_float_figure_nested_seq_and_date(self):
        pic_png = _make_png_bytes(10, 10)
        body_rels = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="img1" Type="urn:fb3:image" Target="img/scheme.png"/>'
            "</Relationships>"
        )
        desc_xml = (
            '<?xml version="1.0" encoding="utf-8"?>'
            "<fb3-description>"
            "<title><main>Богатая разметка</main></title>"
            '<fb3-relations><subject link="author"><first-name>Жюль</first-name><last-name>Верн</last-name></subject></fb3-relations>'
            "<lang>ru</lang>"
            '<written><lang>fr</lang><date value="1869-01-01">1869</date></written>'
            '<sequence name="Необыкновенные путешествия"><sequence name="Капитан Немо" number="2"/></sequence>'
            "</fb3-description>"
        )
        body_xml = (
            '<?xml version="1.0" encoding="utf-8"?>'
            "<fb3-body>"
            '<section id="sec1">'
            "<title><p>Глава 1</p></title>"
            '<p>Смотрите <a href="#m_future">маркер ниже</a> и <a href="#m_second">второй маркер</a>.</p>'
            "<p>Стили: <underline>подчёркнутый</underline>, <spacing>разрядка</spacing>, <smallcaps>капитель</smallcaps>.</p>"
            '<p><marker id="m_future"/>Абзац с двумя маркерами <marker id="m_second"/>внутри.</p>'
            '<float id="flt1"><title><p>Справка</p></title><p>Текст врезки.</p><img src="img1" alt="Врезка"/></float>'
            '<figure><img src="img1" alt="Схема Наутилуса"/><figcaption>Рис. 1. Схема</figcaption></figure>'
            "</section>"
            "</fb3-body>"
        )
        fb3_data = _build_zip_bytes(
            {
                "[Content_Types].xml": "<Types/>",
                "fb3/description.xml": desc_xml,
                "fb3/body.xml": body_xml,
                "fb3/_rels/body.xml.rels": body_rels,
                "fb3/img/scheme.png": pic_png,
            }
        )
        fb2_bytes = fb3_bytes_to_fb2_bytes(fb3_data)
        root = ET.fromstring(fb2_bytes)

        date_el = root.find(f".//{_tag('title-info')}/{_tag('date')}")
        self.assertIsNotNone(date_el)
        self.assertEqual(date_el.attrib.get("value"), "1869-01-01")
        self.assertEqual(date_el.text, "1869")
        self.assertEqual(root.findtext(f".//{_tag('src-lang')}"), "fr")

        seqs = root.findall(f".//{_tag('title-info')}/{_tag('sequence')}")
        self.assertEqual(len(seqs), 2)
        self.assertEqual(seqs[0].attrib.get("name"), "Капитан Немо")
        self.assertEqual(seqs[0].attrib.get("number"), "2")
        self.assertEqual(seqs[1].attrib.get("name"), "Необыкновенные путешествия")

        styles = {el.attrib.get("name"): "".join(el.itertext()) for el in root.iter(_tag("style"))}
        self.assertEqual(styles.get("underline"), "подчёркнутый")
        self.assertEqual(styles.get("spacing"), "разрядка")
        self.assertEqual(styles.get("smallcaps"), "капитель")

        href_attr = f"{{{XLINK_NS}}}href"
        all_ids = {el.attrib.get("id") for el in root.iter() if el.attrib.get("id")}
        self.assertIn("m_future", all_ids)
        internal_links = [a.attrib.get(href_attr) for a in root.iter(_tag("a"))]
        self.assertEqual(internal_links, ["#m_future", "#m_future"])

        cite = root.find(f".//{_tag('cite')}")
        self.assertIsNotNone(cite)
        self.assertEqual(cite.attrib.get("id"), "flt1")
        self.assertEqual(cite.findtext(_tag("subtitle")), "Справка")
        cite_img = cite.find(f"{_tag('p')}/{_tag('image')}")
        self.assertIsNotNone(cite_img)
        self.assertEqual(cite_img.attrib.get("alt"), "Врезка")

        body_imgs = list(root.find(_tag("body")).iter(_tag("image")))
        alts = [img.attrib.get("alt") for img in body_imgs]
        self.assertIn("Схема Наутилуса", alts)
        em_texts = ["".join(em.itertext()) for em in root.iter(_tag("emphasis"))]
        self.assertIn("Рис. 1. Схема", em_texts)

    def test_fast_extract_fb3_metadata_and_cover_skips_body_xml(self):
        cover_jpg = _make_jpeg_bytes(14, 18)
        root_rels = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="r1" Type="urn:fb3/Book" Target="fb3/description.xml"/>'
            '<Relationship Id="r2" Type="urn:fb3/metadata/thumbnail" Target="fb3/cover.jpg"/>'
            "</Relationships>"
        )
        desc_xml = (
            '<?xml version="1.0" encoding="utf-8"?>'
            "<fb3-description>"
            "<title><main>Быстрый предпросмотр</main></title>"
            '<fb3-relations><subject link="author"><first-name>Анна</first-name><last-name>Ковалева</last-name></subject></fb3-relations>'
            "<lang>ru</lang>"
            '<written><lang>en</lang><date value="2024">2024</date></written>'
            '<sequence name="Серия" number="4"/>'
            "<annotation><p>Аннотация для быстрого превью.</p></annotation>"
            "<paper-publish-info><publisher>АСТ</publisher><isbn>978-5-17-000002-8</isbn></paper-publish-info>"
            "</fb3-description>"
        )
        fb3_data = _build_zip_bytes(
            {
                "[Content_Types].xml": "<Types/>",
                "_rels/.rels": root_rels,
                "fb3/description.xml": desc_xml,
                "fb3/body.xml": "<unclosed-body-tag>",
                "fb3/cover.jpg": cover_jpg,
            }
        )

        meta, cov, mime = extract_fb3_metadata_and_cover(fb3_data)
        self.assertEqual(meta["title"], "Быстрый предпросмотр")
        self.assertEqual(meta["first"], "Анна")
        self.assertEqual(meta["last"], "Ковалева")
        self.assertEqual(meta["series"], "Серия")
        self.assertEqual(meta["num"], "4")
        self.assertEqual(meta["date"], "2024")
        self.assertEqual(meta["src_lang"], "en")
        self.assertEqual(meta["publisher"], "АСТ")
        self.assertEqual(meta["isbn"], "978-5-17-000002-8")
        self.assertIn("Аннотация для быстрого превью.", meta["annotation"])
        self.assertIsNotNone(cov)
        self.assertEqual(mime, "image/jpeg")

        with tempfile.TemporaryDirectory() as td:
            fp = os.path.join(td, "fast.fb3")
            with open(fp, "wb") as fh:
                fh.write(fb3_data)
            meta_no_cov, cov_none, mime_none = extract_fb3_metadata_and_cover(fp, include_cover=False)
            self.assertEqual(meta_no_cov["title"], "Быстрый предпросмотр")
            self.assertIsNone(cov_none)
            self.assertIsNone(mime_none)

    def test_inpx_fast_fb3_preview_direct_and_archived(self):
        from core.inpx_parser import load_book_preview_details

        cover_jpg = _make_jpeg_bytes(12, 16)
        root_rels = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="r1" Type="urn:fb3/Book" Target="fb3/description.xml"/>'
            '<Relationship Id="r2" Type="urn:fb3/metadata/thumbnail" Target="fb3/cover.jpg"/>'
            "</Relationships>"
        )
        desc_xml = (
            '<?xml version="1.0" encoding="utf-8"?>'
            "<fb3-description>"
            "<title><main>Превью INPX FB3</main></title>"
            "<annotation><p>Краткое описание книги из INPX.</p></annotation>"
            "<lang>ru</lang>"
            "</fb3-description>"
        )
        fb3_raw = _build_zip_bytes(
            {
                "[Content_Types].xml": "<Types/>",
                "_rels/.rels": root_rels,
                "fb3/description.xml": desc_xml,
                "fb3/body.xml": "<unclosed-body>",
                "fb3/cover.jpg": cover_jpg,
            }
        )

        with tempfile.TemporaryDirectory() as td:
            inpx_path = os.path.join(td, "lib.inpx")
            with open(inpx_path, "wb") as fh:
                fh.write(_build_zip_bytes({"collection.info": "Test\n"}))
            direct_path = os.path.join(td, "book1.fb3")
            with open(direct_path, "wb") as fh:
                fh.write(fb3_raw)
            pack_zip = os.path.join(td, "pack.zip")
            with open(pack_zip, "wb") as fh:
                fh.write(_build_zip_bytes({"book2.fb3": fb3_raw}))

            prev_direct = load_book_preview_details(inpx_path, {"file": "book1", "ext": "fb3", "folder": ""})
            self.assertTrue(prev_direct["found"])
            self.assertEqual(prev_direct["annotation"], "Краткое описание книги из INPX.")
            self.assertIsNotNone(prev_direct["cover_bytes"])
            self.assertEqual(prev_direct["cover_mime"], "image/jpeg")

            prev_arch = load_book_preview_details(inpx_path, {"file": "book2", "ext": "fb3", "folder": "pack.zip"})
            self.assertTrue(prev_arch["found"])
            self.assertEqual(prev_arch["archive_entry"], "book2.fb3")
            self.assertEqual(prev_arch["annotation"], "Краткое описание книги из INPX.")
            self.assertIsNotNone(prev_arch["cover_bytes"])

    def test_opds_feed_and_server_serve_fb3_with_proper_mime_and_cover(self):
        from types import SimpleNamespace

        from core.lan_server import LanDeliveryServer, _LanRequestHandler
        from core.opds_feed import ATOM_NS, REL_ACQ, render_inpx_acquisition_feed

        class _FakeSocket:
            def __init__(self, raw_req: bytes):
                self._rfile = io.BytesIO(raw_req)
                self._wfile = io.BytesIO()

            def makefile(self, mode: str, *_a, **_kw):
                return self._rfile if "r" in mode else self._wfile

            def sendall(self, data: bytes) -> None:
                self._wfile.write(data)

            def settimeout(self, _t: float) -> None:
                pass

            def close(self) -> None:
                pass

            @property
            def response_bytes(self) -> bytes:
                return self._wfile.getvalue()

        def _dispatch(owner: LanDeliveryServer, path: str) -> tuple[int, dict[str, str], bytes]:
            raw_req = f"GET {path} HTTP/1.1\r\nHost: localhost\r\n\r\n".encode()
            sock = _FakeSocket(raw_req)
            _LanRequestHandler(sock, ("127.0.0.1", 54321), SimpleNamespace(owner=owner))
            head, _, body = sock.response_bytes.partition(b"\r\n\r\n")
            lines = head.decode("iso-8859-1").split("\r\n")
            status = int(lines[0].split(" ", 2)[1])
            hdrs = {}
            for ln in lines[1:]:
                if ":" in ln:
                    k, v = ln.split(":", 1)
                    hdrs[k.strip()] = v.strip()
            return status, hdrs, body

        book_row = {
            "id": 1,
            "title": "Звёздный FB3",
            "author": "Иван Петров",
            "series": "Цикл",
            "serno": "1",
            "file": "star1",
            "ext": "fb3",
            "folder": "",
            "size": 12345,
            "lang": "ru",
            "genres": "sf_space",
        }
        feed_xml = render_inpx_acquisition_feed(
            "",
            feed_id="urn:test:inpx:fb3",
            title="Test FB3",
            books=[book_row],
            self_href="/opds/test",
            convert_format="epub3",
            can_convert=True,
        )
        root = ET.fromstring(feed_xml)
        acq_links = [
            el for el in root.iter(f"{{{ATOM_NS}}}link") if el.attrib.get("rel") == REL_ACQ
        ]
        self.assertEqual(len(acq_links), 2)
        self.assertEqual(acq_links[0].attrib.get("href"), "/opds/book/1/fb3")
        self.assertEqual(acq_links[0].attrib.get("type"), "application/fb3+zip")
        self.assertEqual(acq_links[0].attrib.get("title"), "FB3")
        self.assertEqual(acq_links[1].attrib.get("href"), "/opds/book/1/epub3")
        self.assertEqual(acq_links[1].attrib.get("type"), "application/epub+zip")

        cover_jpg = _make_jpeg_bytes(10, 14)
        fb3_raw = _build_zip_bytes(
            {
                "[Content_Types].xml": "<Types/>",
                "_rels/.rels": (
                    '<?xml version="1.0" encoding="utf-8"?>'
                    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                    '<Relationship Id="r1" Type="urn:fb3/Book" Target="fb3/description.xml"/>'
                    '<Relationship Id="r2" Type="urn:fb3/metadata/thumbnail" Target="fb3/cover.jpg"/>'
                    "</Relationships>"
                ),
                "fb3/description.xml": "<fb3-description><title><main>Звёздный FB3</main></title></fb3-description>",
                "fb3/body.xml": "<unclosed-body>",
                "fb3/cover.jpg": cover_jpg,
            }
        )

        with tempfile.TemporaryDirectory() as td:
            inpx_path = os.path.join(td, "lib.inpx")
            db_path = os.path.join(td, "lib.sqlite")
            with open(inpx_path, "wb") as fh:
                fh.write(_build_zip_bytes({"collection.info": "Test\n"}))
            with open(db_path, "wb") as fh:
                fh.write(b"dummy")
            with open(os.path.join(td, "star1.fb3"), "wb") as fh:
                fh.write(fb3_raw)

            class _FakeInpxIndex:
                def __init__(self, path):
                    self.db_path = path

                def get_book_by_id(self, bid):
                    return book_row if bid == 1 else None

            srv = LanDeliveryServer(
                inpx_index=_FakeInpxIndex(db_path),
                inpx_path=inpx_path,
                opds_enabled=True,
                lan_only=True,
            )
            try:
                st_cov, hdrs_cov, body_cov = _dispatch(srv, "/opds/cover/1")
                self.assertEqual(st_cov, 200)
                self.assertEqual(hdrs_cov.get("Content-Type"), "image/jpeg")
                self.assertTrue(len(body_cov) > 0)

                st_book, hdrs_book, body_book = _dispatch(srv, "/opds/book/1/fb3")
                self.assertEqual(st_book, 200)
                self.assertEqual(hdrs_book.get("Content-Type"), "application/fb3+zip")
                self.assertEqual(body_book, fb3_raw)
            finally:
                srv.stop()


if __name__ == "__main__":
    unittest.main()
