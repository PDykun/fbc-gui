"""Модульные тесты атомарной обратной записи метаданных и обложки в FB3 (core/fb3_writeback.py)."""

import base64
import io
import os
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile
from unittest import mock

from core import fb3_writeback
from core.fb2.common import HAS_PIL, Image
from core.fb2.metadata import parse_metadata, save_book_changes_to_source
from core.fb2.xml_io import extract_cover_from_fb2, load_book_xml
from core.fb3_importer import Fb3DrmError, Fb3Error, fb3_file_to_fb2_bytes
from core.fb3_writeback import save_fb3_metadata_to_source


def _make_png_bytes(width: int = 10, height: int = 12, color=(30, 90, 180, 255)) -> bytes:
    if HAS_PIL and Image is not None:
        buf = io.BytesIO()
        img = Image.new("RGBA", (width, height), color)
        img.save(buf, format="PNG")
        return buf.getvalue()
    return base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4z8AAAAMBAQAY3Y2wAAAAAElFTkSuQmCC"
    )


def _make_jpeg_bytes(width: int = 10, height: int = 12, color=(210, 90, 40)) -> bytes:
    if HAS_PIL and Image is not None:
        buf = io.BytesIO()
        img = Image.new("RGB", (width, height), color)
        img.save(buf, format="JPEG")
        return buf.getvalue()
    return _make_png_bytes(width, height)


def _build_zip_bytes(entries: dict[str, bytes | str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            raw = data.encode("utf-8") if isinstance(data, str) else data
            zf.writestr(name, raw)
    return buf.getvalue()


def _sample_fb3_with_cover(cover_jpg: bytes, body_xml: str | None = None) -> bytes:
    content_types = """<?xml version="1.0" encoding="utf-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Default Extension="jpg" ContentType="image/jpeg"/>
</Types>"""

    root_rels = """<?xml version="1.0" encoding="utf-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rIdBook"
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

    desc_xml = """<?xml version="1.0" encoding="utf-8"?>
<fb3-description xmlns="http://www.fictionbook.org/FictionBook3/description" id="fb3-orig-77">
  <title>
    <main>Старое название</main>
    <sub>Подзаголовок</sub>
  </title>
  <fb3-relations>
    <subject id="au1" link="author">
      <first-name>Иван</first-name>
      <last-name>Иванов</last-name>
      <title><main>Иван Иванов</main></title>
    </subject>
    <subject id="ill1" link="illustrator">
      <first-name>Ольга</first-name>
      <last-name>Рисовалова</last-name>
    </subject>
  </fb3-relations>
  <fb3-classification>
    <subject>sf_space</subject>
  </fb3-classification>
  <lang>ru</lang>
  <written><lang>en</lang></written>
  <sequence name="Старая серия" number="1"/>
  <annotation><p>Исходная аннотация.</p></annotation>
  <paper-publish-info>
    <publisher>АСТ</publisher>
    <city>Москва</city>
    <year>2024</year>
    <isbn>978-5-17-000001-1</isbn>
  </paper-publish-info>
  <custom-litres-tag attr="keep-me">Сохранённое поле</custom-litres-tag>
</fb3-description>"""

    body = body_xml or (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<fb3-body xmlns="http://www.fictionbook.org/FictionBook3/body">'
        "<section><title><p>Глава 1</p></title><p>Нетронутый текст книги.</p></section>"
        "</fb3-body>"
    )

    return _build_zip_bytes(
        {
            "[Content_Types].xml": content_types,
            "_rels/.rels": root_rels,
            "fb3/description.xml": desc_xml,
            "fb3/_rels/description.xml.rels": desc_rels,
            "fb3/body.xml": body,
            "fb3/img/cover.jpg": cover_jpg,
        }
    )


class TestFb3Writeback(unittest.TestCase):
    def test_roundtrip_metadata_and_preserve_unknown_tags_and_body(self):
        old_cover = _make_jpeg_bytes(10, 14, color=(200, 50, 50))
        body_raw = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<fb3-body xmlns="http://www.fictionbook.org/FictionBook3/body">'
            "<section><title><p>Глава 1</p></title><p>Байт-в-байт сохранённый текст.</p></section>"
            "</fb3-body>"
        )
        fb3_data = _sample_fb3_with_cover(old_cover, body_xml=body_raw)

        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "book.fb3")
            with open(path, "wb") as fh:
                fh.write(fb3_data)

            orig_meta = parse_metadata(fb3_file_to_fb2_bytes(path))
            new_meta = {
                "title": "Новое название",
                "first": "Пётр",
                "mid": "Алексеевич",
                "last": "Смирнов",
                "translator_first": "Мария",
                "translator_middle": "",
                "translator_last": "Волкова",
                "genres": ["sf_cyberpunk", "det_noir"],
                "lang": "en",
                "series": "Новая серия",
                "num": "5",
                "annotation": "Первый абзац.\n\nВторой абзац.",
                "publisher": "Эксмо",
                "isbn": "978-5-04-999999-9",
            }

            save_fb3_metadata_to_source(path, new_meta, orig_meta=orig_meta)

            reloaded_fb2 = fb3_file_to_fb2_bytes(path)
            meta_after = parse_metadata(reloaded_fb2)
            self.assertEqual(meta_after["title"], "Новое название")
            self.assertEqual(meta_after["first"], "Пётр")
            self.assertEqual(meta_after["mid"], "Алексеевич")
            self.assertEqual(meta_after["last"], "Смирнов")
            self.assertEqual(meta_after["translator_first"], "Мария")
            self.assertEqual(meta_after["translator_last"], "Волкова")
            self.assertEqual(meta_after["genres"], ["sf_cyberpunk", "det_noir"])
            self.assertEqual(meta_after["lang"], "en")
            self.assertEqual(meta_after["series"], "Новая серия")
            self.assertEqual(meta_after["num"], "5")
            self.assertIn("Первый абзац.", meta_after["annotation"])
            self.assertIn("Второй абзац.", meta_after["annotation"])
            self.assertEqual(meta_after["publisher"], "Эксмо")
            self.assertEqual(meta_after["isbn"], "978-5-04-999999-9")

            with zipfile.ZipFile(path, "r") as zf:
                self.assertIsNone(zf.testzip())
                self.assertEqual(zf.read("fb3/body.xml").decode("utf-8"), body_raw)
                desc_text = zf.read("fb3/description.xml").decode("utf-8")
                self.assertIn("custom-litres-tag", desc_text)
                self.assertIn("keep-me", desc_text)
                self.assertIn('link="illustrator"', desc_text)
                self.assertIn("Ольга", desc_text)
                self.assertIn("<city>Москва</city>", desc_text)
                self.assertIn("<year>2024</year>", desc_text)
                self.assertIn("<written>", desc_text)

    def test_cover_replace_same_ext_and_format_change_updates_rels_and_content_types(self):
        old_jpg = _make_jpeg_bytes(8, 10, color=(200, 10, 10))
        new_jpg = _make_jpeg_bytes(16, 20, color=(10, 200, 10))
        new_png = _make_png_bytes(14, 18, color=(20, 40, 220, 255))

        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "cover_test.fb3")
            with open(path, "wb") as fh:
                fh.write(_sample_fb3_with_cover(old_jpg))

            # 1. Замена JPEG -> JPEG на месте
            save_fb3_metadata_to_source(
                path,
                {},
                cover_bytes=new_jpg,
                cover_mime="image/jpeg",
                cover_modified=True,
            )
            with zipfile.ZipFile(path, "r") as zf:
                self.assertEqual(zf.read("fb3/img/cover.jpg"), new_jpg)

            # 2. Замена JPEG -> PNG (должны обновиться .rels, [Content_Types].xml и удалиться .jpg)
            save_fb3_metadata_to_source(
                path,
                {},
                cover_bytes=new_png,
                cover_mime="image/png",
                cover_modified=True,
            )
            with zipfile.ZipFile(path, "r") as zf:
                names = set(zf.namelist())
                self.assertIn("fb3/img/cover.png", names)
                self.assertNotIn("fb3/img/cover.jpg", names)
                self.assertEqual(zf.read("fb3/img/cover.png"), new_png)
                ct_root = ET.fromstring(zf.read("[Content_Types].xml"))
                exts = {
                    (el.attrib.get("Extension") or "").lower(): el.attrib.get("ContentType")
                    for el in ct_root
                    if el.tag.endswith("Default")
                }
                self.assertEqual(exts.get("png"), "image/png")

            cov_bytes, cov_mime = extract_cover_from_fb2(load_book_xml(path))
            self.assertIsNotNone(cov_bytes)
            self.assertEqual(cov_mime, "image/png")

    def test_add_cover_to_coverless_fb3_and_save_via_metadata_facade(self):
        fb3_no_cover = _build_zip_bytes(
            {
                "[Content_Types].xml": (
                    '<?xml version="1.0" encoding="utf-8"?>'
                    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                    '<Default Extension="xml" ContentType="application/xml"/>'
                    "</Types>"
                ),
                "fb3/description.xml": (
                    '<?xml version="1.0" encoding="utf-8"?>'
                    '<fb3-description xmlns="http://www.fictionbook.org/FictionBook3/description">'
                    "<title><main>Без обложки</main></title>"
                    "<lang>ru</lang>"
                    "</fb3-description>"
                ),
                "fb3/body.xml": (
                    '<?xml version="1.0" encoding="utf-8"?>'
                    '<fb3-body xmlns="http://www.fictionbook.org/FictionBook3/body">'
                    "<section><p>Текст</p></section>"
                    "</fb3-body>"
                ),
            }
        )
        new_png = _make_png_bytes(12, 16)

        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "no_cover.fb3")
            with open(path, "wb") as fh:
                fh.write(fb3_no_cover)

            book_data = {
                "path": path,
                "archive_entry": None,
                "source_format": "FB3",
                "meta": {
                    "title": "Теперь с обложкой",
                    "first": "Анна",
                    "mid": "",
                    "last": "Ковалева",
                    "series": "",
                    "num": "",
                    "genres": ["prose_contemporary"],
                    "lang": "ru",
                    "annotation": "",
                    "translator_first": "",
                    "translator_middle": "",
                    "translator_last": "",
                    "publisher": "",
                    "isbn": "",
                },
                "orig_meta": parse_metadata(load_book_xml(path)),
                "cover_bytes": new_png,
                "cover_mime": "image/png",
                "cover_modified": True,
                "warnings": [],
            }
            saved_path, updates = save_book_changes_to_source(book_data, mutate=True, return_updates=True)
            self.assertEqual(saved_path, path)
            self.assertFalse(book_data["cover_modified"])
            self.assertEqual(updates["orig_meta"]["title"], "Теперь с обложкой")

            reloaded = load_book_xml(path)
            self.assertEqual(parse_metadata(reloaded)["title"], "Теперь с обложкой")
            cov_bytes, cov_mime = extract_cover_from_fb2(reloaded)
            self.assertIsNotNone(cov_bytes)
            self.assertEqual(cov_mime, "image/png")

    def test_drm_missing_description_and_zip_budget_rejected_without_corrupting_file(self):
        drm_fb3 = _build_zip_bytes(
            {
                "fb3/drm.xml": "<drm/>",
                "fb3/description.xml": "<fb3-description><title><main>DRM</main></title></fb3-description>",
                "fb3/body.xml": "<fb3-body><p>Secret</p></fb3-body>",
            }
        )
        no_desc_fb3 = _build_zip_bytes(
            {
                "fb3/body.xml": "<fb3-body><p>No desc</p></fb3-body>",
            }
        )
        normal_fb3 = _sample_fb3_with_cover(_make_jpeg_bytes(8, 8))

        with tempfile.TemporaryDirectory() as td:
            drm_path = os.path.join(td, "drm.fb3")
            no_desc_path = os.path.join(td, "no_desc.fb3")
            budget_path = os.path.join(td, "budget.fb3")
            with open(drm_path, "wb") as fh:
                fh.write(drm_fb3)
            with open(no_desc_path, "wb") as fh:
                fh.write(no_desc_fb3)
            with open(budget_path, "wb") as fh:
                fh.write(normal_fb3)

            with self.assertRaises(Fb3DrmError):
                save_fb3_metadata_to_source(drm_path, {"title": "Hack"})
            with open(drm_path, "rb") as fh:
                self.assertEqual(fh.read(), drm_fb3)

            with self.assertRaises(Fb3Error):
                save_fb3_metadata_to_source(no_desc_path, {"title": "Fail"})
            with open(no_desc_path, "rb") as fh:
                self.assertEqual(fh.read(), no_desc_fb3)

            with mock.patch.object(fb3_writeback, "_MAX_TOTAL_UNCOMPRESSED_BYTES", 256):
                with self.assertRaises(Fb3Error):
                    save_fb3_metadata_to_source(budget_path, {"title": "Too Big"})
            with open(budget_path, "rb") as fh:
                self.assertEqual(fh.read(), normal_fb3)


if __name__ == "__main__":
    unittest.main()
