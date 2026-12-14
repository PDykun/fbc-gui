"""Регрессионные тесты core/epub_writeback.py и core/fb3_writeback.py (Wave 2: F-27)."""

import os
import tempfile
import unittest
import zipfile
from unittest.mock import patch

from core.epub_writeback import save_epub_metadata_to_source
from core.fb3_writeback import save_fb3_metadata_to_source


def _make_minimal_epub(path: str) -> None:
    container = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
        "<rootfiles>"
        '<rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>'
        "</rootfiles></container>"
    )
    opf = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">'
        '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
        '<dc:identifier id="uid">urn:uuid:1234</dc:identifier>'
        "<dc:title>Original Title</dc:title>"
        "<dc:language>ru</dc:language>"
        "</metadata>"
        "<manifest></manifest>"
        "<spine></spine>"
        "</package>"
    )
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("mimetype", b"application/epub+zip", compress_type=zipfile.ZIP_STORED)
        zf.writestr("META-INF/container.xml", container.encode("utf-8"))
        zf.writestr("OEBPS/content.opf", opf.encode("utf-8"))


def _make_minimal_fb3(path: str) -> None:
    rels = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="r1" '
        'Type="http://www.fictionbook.org/FictionBook3/relationships/Book" '
        'Target="fb3/description.xml"/>'
        "</Relationships>"
    )
    desc = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<fb3-description xmlns="http://www.fictionbook.org/FictionBook3/description">'
        "<title><main>Original FB3</main></title>"
        "</fb3-description>"
    )
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("_rels/.rels", rels.encode("utf-8"))
        zf.writestr("fb3/description.xml", desc.encode("utf-8"))


class TestWritebackGuards(unittest.TestCase):
    def test_epub_cover_modified_without_bytes_raises_value_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            epub_fp = os.path.join(tmp, "book.epub")
            _make_minimal_epub(epub_fp)
            with self.assertRaises(ValueError):
                save_epub_metadata_to_source(
                    epub_fp,
                    {"title": "Updated"},
                    cover_bytes=None,
                    cover_modified=True,
                )

    def test_fb3_cover_modified_without_bytes_raises_value_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            fb3_fp = os.path.join(tmp, "book.fb3")
            _make_minimal_fb3(fb3_fp)
            with self.assertRaises(ValueError):
                save_fb3_metadata_to_source(
                    fb3_fp,
                    {"title": "Updated"},
                    cover_bytes=None,
                    cover_modified=True,
                )

    def test_epub_cleanup_oserror_does_not_mask_original_exception(self):
        with tempfile.TemporaryDirectory() as tmp:
            epub_fp = os.path.join(tmp, "book.epub")
            _make_minimal_epub(epub_fp)
            with (
                patch("core.epub_writeback.atomic_replace", side_effect=RuntimeError("replace boom")),
                patch("core.epub_writeback.os.remove", side_effect=PermissionError("locked")),
            ):
                with self.assertRaisesRegex(RuntimeError, "replace boom"):
                    save_epub_metadata_to_source(epub_fp, {"title": "New Title"})

    def test_fb3_cleanup_oserror_does_not_mask_original_exception(self):
        with tempfile.TemporaryDirectory() as tmp:
            fb3_fp = os.path.join(tmp, "book.fb3")
            _make_minimal_fb3(fb3_fp)
            with (
                patch("core.fb3_writeback.atomic_replace", side_effect=RuntimeError("fb3 replace boom")),
                patch("core.fb3_writeback.os.remove", side_effect=PermissionError("locked")),
            ):
                with self.assertRaisesRegex(RuntimeError, "fb3 replace boom"):
                    save_fb3_metadata_to_source(fb3_fp, {"title": "New Title"})


if __name__ == "__main__":
    unittest.main()
