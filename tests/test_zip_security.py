"""Синтетические регрессионные тесты безопасности потокового чтения ZIP и границ HUFF/CDIC."""

import io
import os
import struct
import tempfile
import unittest
import zipfile
from unittest.mock import patch

import core.epub_importer as epub_mod
import core.fb2.xml_io as xml_io_mod
import core.inpx_library as inpx_mod
from core.mobi_importer import MobiError, _HuffCdicDecoder
from core.zip_security import (
    ZipReadBudget,
    ZipSecurityError,
    iter_zip_entry_lines_streaming,
    read_zip_entry_streaming,
)


def _make_huff_record() -> bytes:
    """Формирует минимально валидную запись HUFF для тестирования разбора CDIC."""
    header = b"HUFF" + struct.pack(">IIIII", 24, 24, 24 + 1024, 0, 0)
    dict1 = b"\x00" * 1024
    dict2 = b"\x00" * 256
    return header + dict1 + dict2


class TestZipSecurityAndHuffBounds(unittest.TestCase):
    def test_spoofed_file_size_rejected_mid_stream(self):
        """ZIP-запись с поддельным info.file_size отклоняется потоково по фактическим распакованным байтам."""
        import random

        # 1. Прямая проверка потокового счётчика при поддельном info.file_size=16 и реальном потоке 20 КБ
        class _FakeSpoofedZip:
            def __init__(self, payload: bytes):
                self._payload = payload
                self.bytes_served = 0

            def open(self, _info, _mode="r"):
                parent = self

                class _CountingStream(io.BytesIO):
                    def read(self, size=-1):
                        chunk = super().read(size)
                        parent.bytes_served += len(chunk)
                        return chunk

                return _CountingStream(self._payload)

        fake_info = zipfile.ZipInfo("spoofed.xml")
        fake_info.file_size = 16
        fake_info.compress_size = 16
        fake_info.compress_type = zipfile.ZIP_DEFLATED

        fake_zf = _FakeSpoofedZip(b"A" * 20_000)
        with self.assertRaises(ZipSecurityError):
            read_zip_entry_streaming(fake_zf, fake_info, max_bytes=4096, max_compression_ratio=None, chunk_size=1024)
        # Поток должен оборваться сразу после превышения лимита (~4097 байт), не читая все 20 КБ
        self.assertLessEqual(fake_zf.bytes_served, 4096 + 1024)

        fake_zf_lines = _FakeSpoofedZip((b"line\n") * 4000)
        with self.assertRaises(ZipSecurityError):
            list(iter_zip_entry_lines_streaming(fake_zf_lines, fake_info, max_bytes=4096, max_compression_ratio=None, chunk_size=1024))
        self.assertLessEqual(fake_zf_lines.bytes_served, 4096 + 1024)

        # 2. Реальный ZipFile с поддельным info.file_size также безопасно отклоняется
        buf = io.BytesIO()
        payload = random.Random(42).randbytes(40_000)
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("payload.txt", payload)
        buf.seek(0)

        with zipfile.ZipFile(buf, "r") as zf:
            info = zf.getinfo("payload.txt")
            info.file_size = 16
            with self.assertRaises((ZipSecurityError, zipfile.BadZipFile)):
                read_zip_entry_streaming(zf, info, max_bytes=4096, max_compression_ratio=None, chunk_size=1024)

    def test_multi_entry_cumulative_zip_bomb_rejected(self):
        """Несколько записей, каждая в пределах лимита файла, отклоняются по кумулятивному бюджету архива."""
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for idx in range(5):
                # Псевдо-несжимаемые данные, чтобы сработал именно кумулятивный лимит, а не ratio
                payload = bytes((i * 31 + idx) & 0xFF for i in range(4000))
                zf.writestr(f"part_{idx}.bin", payload)
        buf.seek(0)

        budget = ZipReadBudget(max_total_bytes=10_000, max_entry_bytes=5000, max_compression_ratio=None)
        with zipfile.ZipFile(buf, "r") as zf:
            read_zip_entry_streaming(zf, "part_0.bin", budget=budget, chunk_size=1024)
            read_zip_entry_streaming(zf, "part_1.bin", budget=budget, chunk_size=1024)
            with self.assertRaises(ZipSecurityError):
                read_zip_entry_streaming(zf, "part_2.bin", budget=budget, chunk_size=1024)

    def test_compression_ratio_bomb_rejected(self):
        """Высокосжатая zip-бомба отклоняется по порогу коэффициента сжатия до исчерпания лимита байт."""
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            # 2 МиБ нулей сжимаются примерно в ~2 КиБ (~1000x > 200x)
            zf.writestr("bomb.xml", b"\x00" * (2 * 1024 * 1024))
        buf.seek(0)

        with zipfile.ZipFile(buf, "r") as zf:
            with self.assertRaises(ZipSecurityError):
                read_zip_entry_streaming(
                    zf,
                    "bomb.xml",
                    max_bytes=50 * 1024 * 1024,
                    max_compression_ratio=200.0,
                    min_ratio_check_bytes=1024 * 1024,
                )

    def test_epub_importer_rejects_spoofed_file_size_on_read_and_save(self):
        """EPUB с поддельным file_size в заголовке отклоняется как при импорте, так и при save-back."""
        with tempfile.TemporaryDirectory() as td:
            epub_path = os.path.join(td, "spoofed.epub")
            container_xml = (
                '<?xml version="1.0"?>'
                '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
                '<rootfiles><rootfile full-path="content.opf" media-type="application/oebps-package+xml"/></rootfiles>'
                "</container>"
            )
            opf_xml = (
                '<?xml version="1.0" encoding="utf-8"?>'
                '<package xmlns="http://www.idpf.org/2007/opf" version="2.0">'
                '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>T</dc:title></metadata>'
                '<manifest><item id="c1" href="ch1.xhtml" media-type="application/xhtml+xml"/></manifest>'
                '<spine><itemref idref="c1"/></spine>'
                "</package>"
            )
            ch1 = "<html xmlns='http://www.w3.org/1999/xhtml'><body><p>" + ("A" * 16_000) + "</p></body></html>"
            with zipfile.ZipFile(epub_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("mimetype", b"application/epub+zip", compress_type=zipfile.ZIP_STORED)
                zf.writestr("META-INF/container.xml", container_xml)
                zf.writestr("content.opf", opf_xml)
                zf.writestr("ch1.xhtml", ch1)

            orig_build = epub_mod._build_zip_index

            def _spoofed_index(zf):
                idx = orig_build(zf)
                if "ch1.xhtml" in idx:
                    idx["ch1.xhtml"].file_size = 10
                return idx

            with (
                patch.object(epub_mod, "_MAX_SINGLE_ENTRY_BYTES", 4096),
                patch.object(epub_mod, "_build_zip_index", side_effect=_spoofed_index),
            ):
                with self.assertRaises(epub_mod.EpubError):
                    epub_mod.epub_to_fb2_bytes(epub_path)

                with self.assertRaises(epub_mod.EpubError):
                    epub_mod.save_epub_metadata_to_source(epub_path, {"title": "New"})

    def test_fb2_zip_iterator_stops_on_cumulative_budget(self):
        """iter_fb2_from_file прекращает распаковку многофайлового ZIP при превышении кумулятивного бюджета."""
        with tempfile.TemporaryDirectory() as td:
            zip_path = os.path.join(td, "multi.zip")
            with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for idx in range(4):
                    body = "".join(chr(65 + ((i + idx) % 26)) for i in range(2500))
                    xml = f'<?xml version="1.0" encoding="utf-8"?><FictionBook><body><section><p>{body}</p></section></body></FictionBook>'
                    zf.writestr(f"book_{idx}.fb2", xml.encode("utf-8"))

            with patch.object(xml_io_mod, "MAX_FB2_ARCHIVE_TOTAL_BYTES", 6000):
                items = list(xml_io_mod.iter_fb2_from_file(zip_path))
            self.assertLess(len(items), 4)
            self.assertGreaterEqual(len(items), 1)

    def test_inpx_build_index_enforces_cumulative_budget(self):
        """InpxLibraryIndex.build_index отклоняет многофайловый INPX при превышении кумулятивного бюджета."""
        with tempfile.TemporaryDirectory() as td:
            inpx_path = os.path.join(td, "bomb.inpx")
            db_path = os.path.join(td, "cache.sqlite")
            with zipfile.ZipFile(inpx_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for idx in range(4):
                    line = (
                        f"Author{idx},Name\x04sf\x04Title{idx}\x04\x04\x04file{idx}\x04100\x04{idx}"
                        f"\x040\x04fb2\x042026-01-01\x04ru\x045\x04kw\n"
                    )
                    zf.writestr(f"part_{idx}.inp", (line * 40).encode("utf-8"))

            idx_obj = inpx_mod.InpxLibraryIndex(db_path)
            try:
                with patch.object(inpx_mod, "MAX_INPX_TOTAL_UNCOMPRESSED_BYTES", 4000):
                    with self.assertRaises(ZipSecurityError):
                        idx_obj.build_index(inpx_path)
            finally:
                idx_obj.close()

    def test_huff_cdic_rejects_invalid_code_len_and_huge_dictionary(self):
        """Повреждённый CDIC с code_len=0, 17, 31, 0xFFFFFFFF или гигантским phrases_count отклоняется до 1<<code_len."""
        huff = _make_huff_record()
        for bad_code_len in (0, 17, 31, 0xFFFFFFFF):
            with self.subTest(code_len=bad_code_len):
                cdic = b"CDIC" + struct.pack(">III", 16, 10, bad_code_len)
                with self.assertRaises(MobiError):
                    _HuffCdicDecoder(huff, [cdic])

        # phrases_count выше лимита словаря должен отклоняться
        cdic_huge = b"CDIC" + struct.pack(">III", 16, 100_000, 10)
        with self.assertRaises(MobiError):
            _HuffCdicDecoder(huff, [cdic_huge])


if __name__ == "__main__":
    unittest.main()
