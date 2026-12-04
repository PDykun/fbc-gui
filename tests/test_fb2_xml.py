"""Unit-тесты декодирования и безопасности пролога FB2 XML (UTF-16/UTF-32 BOM, защита от ENTITY/DOCTYPE)."""

import unittest

from core.fb2.xml_io import (
    _decode_fb2_text,
    _has_disallowed_xml_declarations,
    _parse_fb2_root,
)

_SAMPLE_FB2_XML = """<?xml version="1.0" encoding="utf-16"?>
<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">
  <description>
    <title-info>
      <genre>sf</genre>
      <author><first-name>Иван</first-name><last-name>Ефремов</last-name></author>
      <book-title>Туманность Андромеды</book-title>
      <lang>ru</lang>
    </title-info>
  </description>
  <body><section><p>Привет, космос!</p></section></body>
</FictionBook>"""


class TestFb2XmlDecodingAndSecurity(unittest.TestCase):
    def test_decode_utf16le_and_utf16be_with_bom(self):
        for enc in ("utf-16-le", "utf-16-be"):
            bom = b"\xff\xfe" if enc == "utf-16-le" else b"\xfe\xff"
            raw = bom + _SAMPLE_FB2_XML.encode(enc)
            text = _decode_fb2_text(raw)
            self.assertIn("Туманность Андромеды", text)
            self.assertIn("Привет, космос!", text)
            root = _parse_fb2_root(raw)
            self.assertIsNotNone(root)

    def test_decode_utf16_with_leading_garbage_prefix(self):
        for enc, bom in (("utf-16-le", b"\xff\xfe"), ("utf-16-be", b"\xfe\xff")):
            raw = b"GARBAGE_PREFIX_12345" + bom + _SAMPLE_FB2_XML.encode(enc)
            text = _decode_fb2_text(raw)
            self.assertTrue(text.startswith("<?xml"))
            self.assertIn("Туманность Андромеды", text)
            root = _parse_fb2_root(raw)
            self.assertIsNotNone(root)

    def test_utf16_entity_declaration_rejected_even_with_leading_garbage(self):
        xxe_xml = """<?xml version="1.0" encoding="utf-16"?>
<!DOCTYPE FictionBook [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>
<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">
  <description><title-info><book-title>&xxe;</book-title></title-info></description>
  <body><section><p>Текст</p></section></body>
</FictionBook>"""
        for enc, bom in (("utf-16-le", b"\xff\xfe"), ("utf-16-be", b"\xfe\xff")):
            raw_bom = bom + xxe_xml.encode(enc)
            self.assertTrue(_has_disallowed_xml_declarations(raw_bom))
            self.assertIsNone(_parse_fb2_root(raw_bom))

            raw_garbage = b"NOISE" + bom + xxe_xml.encode(enc)
            self.assertTrue(_has_disallowed_xml_declarations(raw_garbage))
            self.assertIsNone(_parse_fb2_root(raw_garbage))


    def test_fb2_and_epub_xml_decoders_handle_koi8r_and_damaged_utf8(self):
        from core.epub_importer import _decode_xml_bytes
        from core.fb2.xml_io import _decode_fb2_text

        koi8_xml = (
            "<FictionBook><description><title-info>"
            "<book-title>Война и мир - роман Льва Николаевича Толстого</book-title>"
            "</title-info></description></FictionBook>"
        ).encode("koi8-r")
        self.assertIn("Война и мир", _decode_fb2_text(koi8_xml))
        self.assertIn("Война и мир", _decode_xml_bytes(koi8_xml))

        damaged_utf8_xml = (
            "<FictionBook><description><title-info><book-title>Война и мир ".encode()
            + b"\xfe"
            + " Лев Толстой</book-title></title-info></description></FictionBook>".encode()
        )
        fb2_dec = _decode_fb2_text(damaged_utf8_xml)
        epub_dec = _decode_xml_bytes(damaged_utf8_xml)
        self.assertIn("Война и мир", fb2_dec)
        self.assertIn("Лев Толстой", fb2_dec)
        self.assertIn("Война и мир", epub_dec)
        self.assertIn("Лев Толстой", epub_dec)


if __name__ == "__main__":
    unittest.main()
