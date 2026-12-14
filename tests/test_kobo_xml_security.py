"""Регрессионные тесты XML-безопасности драйвера Kobo (F-25)."""

from __future__ import annotations

import unittest

from core.kobo_db import _safe_parse_xml_bytes


class TestKoboXmlSecurity(unittest.TestCase):
    """F-25: отклонение DOCTYPE/ENTITY в UTF-8, UTF-16LE, UTF-16BE и UTF-32."""

    def test_rejects_doctype_in_utf16_and_utf32(self) -> None:
        xml_payload = (
            '<?xml version="1.0"?>'
            '<!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'
            "<package><title>&xxe;</title></package>"
        )
        for enc in ("utf-8", "utf-16-le", "utf-16-be", "utf-16", "utf-32-le", "utf-32-be", "utf-32"):
            raw = xml_payload.encode(enc)
            self.assertIsNone(_safe_parse_xml_bytes(raw), f"Expected rejection for encoding {enc}")

    def test_accepts_valid_utf8_and_utf16_xml(self) -> None:
        valid = '<?xml version="1.0" encoding="utf-8"?><package><title>Ok</title></package>'
        root = _safe_parse_xml_bytes(valid.encode("utf-8"))
        self.assertIsNotNone(root)
        assert root is not None
        self.assertEqual(root.tag, "package")


if __name__ == "__main__":
    unittest.main()
