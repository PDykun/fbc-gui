"""Unit-тесты импорта EPUB / EPUB 3, обратной записи OPF и защиты безопасности."""

import base64
import os
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile

from core.epub_importer import EpubDrmError, EpubError, epub_to_fb2_bytes
from core.fb2_processor import (
    copy_meta_dict,
    extract_cover_from_fb2,
    iter_fb2_from_file,
    parse_metadata,
    repair_book_in_source,
    save_book_changes_to_source,
)

# Минимальный валидный 1x1 PNG
_SAMPLE_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)
# Другой минимальный 1x1 PNG (красный пиксель)
_SAMPLE_PNG_2 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def _create_epub(
    path: str,
    *,
    version: str = "3.0",
    opf_xml: str,
    files: dict[str, bytes | str],
    opf_path: str = "OEBPS/content.opf",
    extra_meta_inf: dict[str, bytes | str] | None = None,
) -> str:
    container_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles>
    <rootfile full-path="{opf_path}" media-type="application/oebps-package+xml"/>
  </rootfiles>
</container>"""
    with zipfile.ZipFile(path, "w") as zf:
        mt = zipfile.ZipInfo("mimetype")
        mt.compress_type = zipfile.ZIP_STORED
        zf.writestr(mt, b"application/epub+zip", compress_type=zipfile.ZIP_STORED)
        zf.writestr("META-INF/container.xml", container_xml.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)
        for name, data in (extra_meta_inf or {}).items():
            raw = data.encode("utf-8") if isinstance(data, str) else data
            zf.writestr(f"META-INF/{name}", raw, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr(opf_path, opf_xml.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)
        for rel_path, data in files.items():
            raw = data.encode("utf-8") if isinstance(data, str) else data
            zf.writestr(rel_path, raw, compress_type=zipfile.ZIP_DEFLATED)
    return path


class TestEpubImporter(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def _make_epub3(self, filename: str = "book3.epub", with_cover: bool = True) -> str:
        cover_item = '<item id="cov" href="images/cover.png" media-type="image/png" properties="cover-image"/>' if with_cover else ""
        opf = f"""<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:identifier id="uid">urn:isbn:978-5-17-123456-0</dc:identifier>
    <dc:title>Космическая одиссея</dc:title>
    <dc:creator id="c1">Артур Чарльз Кларк</dc:creator>
    <dc:contributor id="tr1">Иван Петров</dc:contributor>
    <meta refines="#tr1" property="role" scheme="marc:relators">trl</meta>
    <dc:language>ru-RU</dc:language>
    <dc:publisher>АСТ</dc:publisher>
    <dc:description>&lt;p&gt;Классика фантастики.&lt;/p&gt;</dc:description>
    <dc:subject>sf</dc:subject>
    <meta property="belongs-to-collection" id="col1">Одиссея</meta>
    <meta refines="#col1" property="collection-type">series</meta>
    <meta refines="#col1" property="group-position">1</meta>
  </metadata>
  <manifest>
    <item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>
    <item id="ch1" href="ch1.xhtml" media-type="application/xhtml+xml"/>
    <item id="img1" href="images/pic.png" media-type="image/png"/>
    {cover_item}
  </manifest>
  <spine>
    <itemref idref="ch1"/>
  </spine>
</package>"""
        nav = """<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">
<body><nav epub:type="toc"><ol><li><a href="ch1.xhtml">Глава из оглавления</a></li></ol></nav></body>
</html>"""
        ch1 = """<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE html>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">
<body>
  <p>Привет&nbsp;&mdash; <strong>мир</strong> и <em>звёзды</em><a epub:type="noteref" href="#fn1">1</a>.</p>
  <ul><li>Пункт А</li><li>Пункт Б</li></ul>
  <table><tr><th>Поле</th><td>Значение</td></tr></table>
  <img src="images/pic.png" alt="pic"/>
  <aside id="fn1" epub:type="footnote"><p>Текст сноски 1.</p></aside>
</body>
</html>"""
        files: dict[str, bytes | str] = {
            "OEBPS/nav.xhtml": nav,
            "OEBPS/ch1.xhtml": ch1,
            "OEBPS/images/pic.png": _SAMPLE_PNG,
        }
        if with_cover:
            files["OEBPS/images/cover.png"] = _SAMPLE_PNG
        return _create_epub(os.path.join(self.tmp.name, filename), opf_xml=opf, files=files)

    def _make_epub2(self, filename: str = "book2.epub") -> str:
        opf = """<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="2.0" unique-identifier="uid">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:opf="http://www.idpf.org/2007/opf">
    <dc:title>Дюна</dc:title>
    <dc:creator opf:role="aut">Герберт, Фрэнк</dc:creator>
    <dc:language>ru</dc:language>
    <meta name="cover" content="cover-img"/>
    <meta name="calibre:series" content="Хроники Дюны"/>
    <meta name="calibre:series_index" content="1.0"/>
  </metadata>
  <manifest>
    <item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>
    <item id="cover-img" href="cover.png" media-type="image/png"/>
    <item id="ch1" href="text.xhtml" media-type="application/xhtml+xml"/>
  </manifest>
  <spine toc="ncx">
    <itemref idref="ch1"/>
  </spine>
</package>"""
        ncx = """<?xml version="1.0" encoding="utf-8"?>
<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">
  <navMap><navPoint id="np1"><navLabel><text>Часть 1. Арракис</text></navLabel><content src="text.xhtml"/></navPoint></navMap>
</ncx>"""
        text = """<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml">
<body><p>Пряность должна течь.</p></body>
</html>"""
        return _create_epub(
            os.path.join(self.tmp.name, filename),
            version="2.0",
            opf_xml=opf,
            files={
                "OEBPS/toc.ncx": ncx,
                "OEBPS/cover.png": _SAMPLE_PNG,
                "OEBPS/text.xhtml": text,
            },
        )

    def test_epub3_to_fb2_metadata_toc_footnotes_and_images(self):
        epub_path = self._make_epub3()
        fb2_bytes = epub_to_fb2_bytes(epub_path)
        meta = parse_metadata(fb2_bytes)
        self.assertEqual(meta["title"], "Космическая одиссея")
        self.assertEqual(meta["first"], "Артур")
        self.assertEqual(meta["mid"], "Чарльз")
        self.assertEqual(meta["last"], "Кларк")
        self.assertEqual(meta["translator_first"], "Иван")
        self.assertEqual(meta["translator_last"], "Петров")
        self.assertEqual(meta["series"], "Одиссея")
        self.assertEqual(meta["num"], "1")
        self.assertEqual(meta["publisher"], "АСТ")
        self.assertEqual(meta["isbn"], "9785171234560")
        self.assertEqual(meta["lang"], "ru")
        self.assertIn("Классика фантастики", meta["annotation"])
        self.assertIn("sf", meta["genres"])

        cover_bytes, cover_mime = extract_cover_from_fb2(fb2_bytes)
        self.assertIsNotNone(cover_bytes)
        self.assertEqual(cover_mime, "image/png")

        root = ET.fromstring(fb2_bytes)
        xml_text = fb2_bytes.decode("utf-8")
        self.assertIn("Глава из оглавления", xml_text)
        self.assertIn("\u00a0\u2014", xml_text)
        self.assertIn('name="notes"', xml_text)
        self.assertIn("Текст сноски 1.", xml_text)
        binaries = [el for el in root.iter() if el.tag.endswith("binary")]
        self.assertGreaterEqual(len(binaries), 2)

    def test_epub2_calibre_series_ncx_and_comma_author(self):
        epub_path = self._make_epub2()
        entries = list(iter_fb2_from_file(epub_path))
        self.assertEqual(len(entries), 1)
        _key, entry_name, display_name, fb2_bytes = entries[0]
        self.assertIsNone(entry_name)
        self.assertEqual(display_name, "book2.epub")
        meta = parse_metadata(fb2_bytes)
        self.assertEqual(meta["title"], "Дюна")
        self.assertEqual(meta["first"], "Фрэнк")
        self.assertEqual(meta["last"], "Герберт")
        self.assertEqual(meta["series"], "Хроники Дюны")
        self.assertEqual(meta["num"], "1")
        self.assertIn("Часть 1. Арракис", fb2_bytes.decode("utf-8"))

    def test_drm_rejected_but_font_obfuscation_allowed(self):
        base_opf = (
            '<package xmlns="http://www.idpf.org/2007/opf" version="3.0">'
            '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>Font OK</dc:title></metadata>'
            '<manifest><item id="c1" href="c1.xhtml" media-type="application/xhtml+xml"/></manifest>'
            '<spine><itemref idref="c1"/></spine></package>'
        )
        base_files = {"OEBPS/c1.xhtml": '<html xmlns="http://www.w3.org/1999/xhtml"><body><p>Текст</p></body></html>'}

        # 1. Зашифрованный XHTML -> EpubDrmError
        enc_drm = """<?xml version="1.0" encoding="UTF-8"?>
<encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <EncryptedData>
    <EncryptionMethod Algorithm="http://www.idpf.org/2008/embedding"/>
    <CipherData><CipherReference URI="OEBPS/ch1.xhtml"/></CipherData>
  </EncryptedData>
</encryption>"""
        drm_path = _create_epub(
            os.path.join(self.tmp.name, "drm.epub"),
            opf_xml=base_opf,
            files=base_files,
            extra_meta_inf={"encryption.xml": enc_drm},
        )
        with self.assertRaises(EpubDrmError):
            epub_to_fb2_bytes(drm_path)

        # 2. Обфускация шрифта по стандарту IDPF и Adobe -> разрешено
        for idx, alg in enumerate((
            "http://www.idpf.org/2008/embedding",
            "http://ns.adobe.com/pdf/enc#RC",
        )):
            enc_font = f"""<?xml version="1.0" encoding="UTF-8"?>
<encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <EncryptedData>
    <EncryptionMethod Algorithm="{alg}"/>
    <CipherData><CipherReference URI="OEBPS/fonts/MyFont.otf"/></CipherData>
  </EncryptedData>
</encryption>"""
            font_path = _create_epub(
                os.path.join(self.tmp.name, f"font_ok_{idx}.epub"),
                opf_xml=base_opf,
                files=base_files,
                extra_meta_inf={"encryption.xml": enc_font},
            )
            fb2 = epub_to_fb2_bytes(font_path)
            self.assertEqual(parse_metadata(fb2)["title"], "Font OK")

        # 3. Шрифт без EncryptionMethod или с нестандартным Algorithm -> EpubDrmError
        enc_font_no_alg = """<?xml version="1.0" encoding="UTF-8"?>
<encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <EncryptedData><CipherData><CipherReference URI="OEBPS/fonts/MyFont.otf"/></CipherData></EncryptedData>
</encryption>"""
        no_alg_path = _create_epub(
            os.path.join(self.tmp.name, "font_no_alg.epub"),
            opf_xml=base_opf,
            files=base_files,
            extra_meta_inf={"encryption.xml": enc_font_no_alg},
        )
        with self.assertRaises(EpubDrmError):
            epub_to_fb2_bytes(no_alg_path)

        enc_font_bad_alg = """<?xml version="1.0" encoding="UTF-8"?>
<encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <EncryptedData>
    <EncryptionMethod Algorithm="urn:custom:drm-cipher"/>
    <CipherData><CipherReference URI="OEBPS/fonts/MyFont.otf"/></CipherData>
  </EncryptedData>
</encryption>"""
        bad_alg_path = _create_epub(
            os.path.join(self.tmp.name, "font_bad_alg.epub"),
            opf_xml=base_opf,
            files=base_files,
            extra_meta_inf={"encryption.xml": enc_font_bad_alg},
        )
        with self.assertRaises(EpubDrmError):
            epub_to_fb2_bytes(bad_alg_path)

    def test_xxe_entity_rejected(self):
        xxe_opf = """<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE package [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>&xxe;</dc:title></metadata><manifest/><spine/></package>"""
        xxe_path = _create_epub(os.path.join(self.tmp.name, "xxe.epub"), opf_xml=xxe_opf, files={})
        with self.assertRaises(EpubError):
            epub_to_fb2_bytes(xxe_path)

    def test_utf16_xxe_entity_rejected(self):
        xxe_opf = """<?xml version="1.0" encoding="utf-16"?>
<!DOCTYPE package [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>&xxe;</dc:title></metadata><manifest/><spine/></package>"""
        for idx, (enc, bom) in enumerate((("utf-16-le", b"\xff\xfe"), ("utf-16-be", b"\xfe\xff"))):
            epub_path = os.path.join(self.tmp.name, f"xxe_utf16_{idx}.epub")
            with zipfile.ZipFile(epub_path, "w") as zf:
                zf.writestr("mimetype", b"application/epub+zip", compress_type=zipfile.ZIP_STORED)
                zf.writestr(
                    "META-INF/container.xml",
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
                    '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles>'
                    "</container>",
                )
                zf.writestr("OEBPS/content.opf", bom + xxe_opf.encode(enc))
            with self.assertRaises(EpubError):
                epub_to_fb2_bytes(epub_path)

    def test_windows1251_xhtml_preserves_cyrillic(self):
        opf = """<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="2.0">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>Кириллица</dc:title></metadata>
  <manifest><item id="ch1" href="ch1.xhtml" media-type="application/xhtml+xml"/></manifest>
  <spine><itemref idref="ch1"/></spine>
</package>"""
        ch1_cp1251 = (
            '<?xml version="1.0" encoding="windows-1251"?>\n'
            '<!DOCTYPE html>\n'
            '<html xmlns="http://www.w3.org/1999/xhtml"><body>'
            '<p>Проверка&nbsp;&mdash; кириллический текст в Windows-1251.</p>'
            '</body></html>'
        ).encode("windows-1251")
        epub_path = _create_epub(
            os.path.join(self.tmp.name, "cp1251.epub"),
            version="2.0",
            opf_xml=opf,
            files={"OEBPS/ch1.xhtml": ch1_cp1251},
        )
        fb2_text = epub_to_fb2_bytes(epub_path).decode("utf-8")
        self.assertIn("Проверка\u00a0\u2014 кириллический текст в Windows-1251.", fb2_text)
        self.assertNotIn("\ufffd", fb2_text)

    def test_convert_image_for_fb2_enforces_pixel_limit(self):
        import io
        from unittest.mock import patch

        from PIL import Image as PilImage

        from core.epub_importer import _convert_image_for_fb2

        buf = io.BytesIO()
        PilImage.new("RGB", (20, 20), color=(255, 0, 0)).save(buf, format="BMP")
        bmp_bytes = buf.getvalue()

        with patch("core.fb2.xml_io.MAX_COVER_IMAGE_PIXELS", 100):
            with self.assertRaises(ValueError):
                _convert_image_for_fb2(bmp_bytes, "image/bmp")

    def test_save_metadata_and_cover_writeback_epub3(self):
        epub_path = self._make_epub3("writeback.epub", with_cover=True)
        fb2_before = epub_to_fb2_bytes(epub_path)
        meta = parse_metadata(fb2_before)
        orig_meta = copy_meta_dict(meta)

        meta["title"] = "Новое название"
        meta["first"] = "Станислав"
        meta["mid"] = ""
        meta["last"] = "Лем"
        meta["series"] = "Пиркс"
        meta["num"] = "3"
        meta["publisher"] = "Эксмо"
        meta["isbn"] = "978-5-04-000001-2"
        meta["annotation"] = "Обновлённая аннотация."
        meta["genres"] = ["sf_space"]

        data = {
            "path": epub_path,
            "archive_entry": None,
            "display_name": "writeback.epub",
            "meta": meta,
            "orig_meta": orig_meta,
            "cover_bytes": _SAMPLE_PNG_2,
            "cover_mime": "image/png",
            "cover_modified": True,
        }
        save_book_changes_to_source(data)

        # Проверяем OCF-требование: mimetype первый и ZIP_STORED
        with zipfile.ZipFile(epub_path, "r") as zf:
            infos = zf.infolist()
            self.assertEqual(infos[0].filename, "mimetype")
            self.assertEqual(infos[0].compress_type, zipfile.ZIP_STORED)
            self.assertEqual(zf.read("OEBPS/images/cover.png"), _SAMPLE_PNG_2)

        # Повторное чтение после сохранения
        fb2_after = epub_to_fb2_bytes(epub_path)
        meta_after = parse_metadata(fb2_after)
        self.assertEqual(meta_after["title"], "Новое название")
        self.assertEqual(meta_after["first"], "Станислав")
        self.assertEqual(meta_after["last"], "Лем")
        self.assertEqual(meta_after["series"], "Пиркс")
        self.assertEqual(meta_after["num"], "3")
        self.assertEqual(meta_after["publisher"], "Эксмо")
        self.assertEqual(meta_after["isbn"], "9785040000012")
        self.assertEqual(meta_after["annotation"], "Обновлённая аннотация.")
        self.assertIn("sf_space", meta_after["genres"])
        cov_after, _ = extract_cover_from_fb2(fb2_after)
        self.assertEqual(cov_after, _SAMPLE_PNG_2)

    def test_save_adds_cover_to_coverless_epub(self):
        epub_path = self._make_epub3("nocover.epub", with_cover=False)
        fb2_before = epub_to_fb2_bytes(epub_path)
        self.assertNotIn("coverpage", fb2_before.decode("utf-8"))

        meta = parse_metadata(fb2_before)
        data = {
            "path": epub_path,
            "archive_entry": None,
            "display_name": "nocover.epub",
            "meta": meta,
            "orig_meta": copy_meta_dict(meta),
            "cover_bytes": _SAMPLE_PNG_2,
            "cover_mime": "image/png",
            "cover_modified": True,
        }
        save_book_changes_to_source(data)

        fb2_after = epub_to_fb2_bytes(epub_path)
        cov_after, mime_after = extract_cover_from_fb2(fb2_after)
        self.assertEqual(cov_after, _SAMPLE_PNG_2)
        self.assertEqual(mime_after, "image/png")

    def test_repair_book_in_source_rejects_epub(self):
        epub_path = self._make_epub3("norepair.epub")
        with self.assertRaises(RuntimeError):
            repair_book_in_source({"path": epub_path, "display_name": "norepair.epub"})

    def test_detect_source_format_and_badge_palette(self):
        from core.fb2_processor import detect_source_format
        from ui.widgets import FORMAT_BADGE_STYLES

        epub3_path = self._make_epub3("v3.epub")
        epub2_path = self._make_epub2("v2.epub")
        self.assertEqual(detect_source_format(epub3_path), "EPUB3")
        self.assertEqual(detect_source_format(epub2_path), "EPUB")
        self.assertEqual(detect_source_format("/tmp/novel.fb2"), "FB2")
        self.assertEqual(detect_source_format("/tmp/novel.fb2.zip"), "FB2.ZIP")
        self.assertEqual(detect_source_format("/tmp/archive.zip", "book.fb2"), "FB2.ZIP")

        for key in ("EPUB", "EPUB3", "FB2", "FB2.ZIP"):
            self.assertIn(key, FORMAT_BADGE_STYLES)
            bg, fg = FORMAT_BADGE_STYLES[key]
            self.assertTrue(bg.startswith("#") and fg.startswith("#"))

    def test_book_inspector_hides_repair_button_for_epub(self):
        from PyQt6.QtWidgets import QApplication

        from ui.dialogs.inspector import BookInspectorDialog

        _app = QApplication.instance() or QApplication([])
        dlg_epub = BookInspectorDialog(
            None,
            "sample.epub",
            {"warnings": [{"code": "oversized_image", "severity": "warning", "count": 1}]},
            source_format="EPUB3",
        )
        self.assertTrue(dlg_epub.btn_repair.isHidden())
        self.assertFalse(dlg_epub.btn_repair.isEnabled())

        dlg_fb2 = BookInspectorDialog(
            None,
            "sample.fb2",
            {"warnings": [{"code": "oversized_image", "severity": "warning", "count": 1}]},
            source_format="FB2",
        )
        self.assertFalse(dlg_fb2.btn_repair.isHidden())
        self.assertTrue(dlg_fb2.btn_repair.isEnabled())

    def test_malformed_xhtml_and_opf_recovered_via_lxml(self):
        from unittest.mock import patch

        from core.epub_xml_utils import _safe_parse_xml

        broken_opf = """<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="2.0">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:title>Рок & Ролл</dc:title>
    <dc:creator>Иван Петров</dc:creator>
  </metadata>
  <manifest>
    <item id="ch1" href="ch1.xhtml" media-type="application/xhtml+xml"/>
    <item id="pic" href="images/pic.png" media-type="image/png"/>
  </manifest>
  <spine><itemref idref="ch1"/></spine>
</package>"""
        broken_xhtml = """<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml">
<body>
  <h1>Глава 1</h1>
  <p>Строка до разрыва<br>Строка после разрыва с <b><i>перекрёстными тегами</b></i> и Rock & Roll.</p>
  <img src="images/pic.png" alt="картинка">
  <p>Текст после незакрытого img.</p>
</body>
</html>"""
        epub_path = _create_epub(
            os.path.join(self.tmp.name, "broken_xhtml.epub"),
            version="2.0",
            opf_xml=broken_opf,
            files={
                "OEBPS/ch1.xhtml": broken_xhtml,
                "OEBPS/images/pic.png": _SAMPLE_PNG,
            },
        )
        fb2_bytes = epub_to_fb2_bytes(epub_path)
        meta = parse_metadata(fb2_bytes)
        self.assertEqual(meta["title"], "Рок & Ролл")
        xml_text = fb2_bytes.decode("utf-8")
        self.assertIn("Строка до разрыва", xml_text)
        self.assertIn("Текст после незакрытого img.", xml_text)
        self.assertIn("Rock &amp; Roll", xml_text)
        root = ET.fromstring(fb2_bytes)
        binaries = [el for el in root.iter() if el.tag.endswith("binary")]
        self.assertGreaterEqual(len(binaries), 1)

        # Graceful degradation: без lxml битый XHTML поднимает ET.ParseError
        with patch("core.epub_xml_utils.HAS_LXML", False):
            with self.assertRaises(ET.ParseError):
                _safe_parse_xml(broken_xhtml.encode("utf-8"), html_entities=True)


if __name__ == "__main__":
    unittest.main()
