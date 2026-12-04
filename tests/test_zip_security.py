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

    def test_huff_cdic_dag_bomb_respects_remaining_budget_and_dictionary_limit(self):
        """DAG-бомба HUFF/CDIC останавливается по оставшемуся бюджету max_out - len(out) и лимиту кэша словаря."""
        import core.mobi_importer as mobi_mod

        def _make_dag_decoder(levels: int, leaf_size: int) -> _HuffCdicDecoder:
            dec = _HuffCdicDecoder.__new__(_HuffCdicDecoder)
            # Для каждого байта b: codelen=8, term=0x80, maxcode=((b * 2) << 24) | 0xFFFFFF -> r == b
            dec.dict1 = [(8, 0x80, ((b * 2) << 24) | 0xFFFFFF) for b in range(256)]
            dec.mincode = [0] * 33
            dec.maxcode = [0] * 33
            dec.code_length = 8
            # Уровень 0: терминальный лист; уровень i: два обращения к уровню i-1 (удвоение на каждом шаге)
            entries: list[tuple[bytes, int]] = [(b"X" * leaf_size, 1)]
            for lvl in range(1, levels + 1):
                entries.append((bytes([lvl - 1, lvl - 1]), 0))
            dec.dictionary = entries
            dec._dict_total_bytes = sum(len(s) for s, _ in entries)
            return dec

        # 1. Ограничение по оставшемуся бюджету (max_out - len(out))
        dec_out = _make_dag_decoder(levels=10, leaf_size=64)  # 64 * 2^10 = 65536 > 1000
        with self.assertRaises(MobiError):
            dec_out.unpack(bytes([10]), max_out=1000)

        # 2. Ограничение суммарного размера кэша self.dictionary (_MAX_HUFF_DICTIONARY_BYTES)
        dec_dict = _make_dag_decoder(levels=8, leaf_size=64)  # сумма уровней > 2048 при большом max_out
        with patch.object(mobi_mod, "_MAX_HUFF_DICTIONARY_BYTES", 2048):
            with self.assertRaises(MobiError) as ctx:
                dec_dict.unpack(bytes([8]), max_out=1024 * 1024)
            self.assertIn("dictionary", str(ctx.exception).lower())

    def test_zip_entry_count_limit_enforced_across_importers_and_writers(self):
        """ZIP с числом записей > DEFAULT_MAX_ZIP_ENTRIES отклоняется во всех импортёрах и функциях перезаписи."""
        import core.fb2.converter as conv_mod
        import core.fb2.diagnostics as diag_mod
        import core.fb2.metadata as meta_mod
        import core.zip_security as zip_sec_mod

        valid_fb2 = (
            b'<?xml version="1.0" encoding="utf-8"?>'
            b'<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">'
            b'<description><title-info><book-title>T</book-title></title-info></description>'
            b'<body><section><p>Hi</p></section></body></FictionBook>'
        )

        with tempfile.TemporaryDirectory() as td:
            many_zip = os.path.join(td, "many.zip")
            with zipfile.ZipFile(many_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("book.fb2", valid_fb2)
                for idx in range(5):
                    zf.writestr(f"extra_{idx}.txt", b"x")

            many_inpx = os.path.join(td, "many.inpx")
            with zipfile.ZipFile(many_inpx, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for idx in range(6):
                    zf.writestr(f"p_{idx}.inp", b"")

            many_epub = os.path.join(td, "many.epub")
            with zipfile.ZipFile(many_epub, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("mimetype", b"application/epub+zip", compress_type=zipfile.ZIP_STORED)
                for idx in range(5):
                    zf.writestr(f"ch_{idx}.xhtml", b"<html><body><p>hi</p></body></html>")

            with patch.object(zip_sec_mod, "DEFAULT_MAX_ZIP_ENTRIES", 3):
                # 1. Прямая проверка хелпера
                with zipfile.ZipFile(many_zip, "r") as zf:
                    with self.assertRaises(ZipSecurityError):
                        zip_sec_mod.validate_zip_entries_count(zf)

                # 2. iter_fb2_from_file
                errors = []
                items = list(xml_io_mod.iter_fb2_from_file(many_zip, on_error=lambda *a: errors.append(a)))
                self.assertEqual(items, [])
                self.assertEqual(len(errors), 1)

                # 3. InpxLibraryIndex.build_index
                idx_obj = inpx_mod.InpxLibraryIndex(os.path.join(td, "c.sqlite"))
                try:
                    with self.assertRaises(ZipSecurityError):
                        idx_obj.build_index(many_inpx)
                finally:
                    idx_obj.close()

                # 4. patch_epub_title_classes
                self.assertFalse(conv_mod.patch_epub_title_classes(many_epub, {}))

                # 5. save_book_changes_to_source и repair_book_in_source
                data = {
                    "path": many_zip,
                    "archive_entry": "book.fb2",
                    "display_name": "many.zip",
                    "meta": {"title": "Updated", "last": "A"},
                    "xml": valid_fb2,
                }
                with self.assertRaises(ZipSecurityError):
                    meta_mod.save_book_changes_to_source(data, mutate=False)
                with self.assertRaises(ZipSecurityError):
                    diag_mod.repair_book_in_source(data, mutate=False)

    def test_duplicate_zip_entry_names_read_by_zipinfo_object(self):
        """Архив с дублирующимися именами записей читается по объектам ZipInfo без подмены содержимого."""
        import core.fb2.converter as conv_mod
        import core.fb2.metadata as meta_mod

        fb2_one = (
            b'<?xml version="1.0" encoding="utf-8"?>'
            b'<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">'
            b'<description><title-info><book-title>First</book-title></title-info></description>'
            b'<body><section><p>One</p></section></body></FictionBook>'
        )
        fb2_two = (
            b'<?xml version="1.0" encoding="utf-8"?>'
            b'<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">'
            b'<description><title-info><book-title>Second</book-title></title-info></description>'
            b'<body><section><p>Two</p></section></body></FictionBook>'
        )

        with tempfile.TemporaryDirectory() as td:
            # 1. iter_fb2_from_file читает обе записи с одинаковым именем по ZipInfo (не повторяя последнюю дважды)
            dup_fb2_zip = os.path.join(td, "dup_fb2.zip")
            with zipfile.ZipFile(dup_fb2_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("book.fb2", fb2_one)
                zf.writestr("book.fb2", fb2_two)

            yielded = [xb for _sk, _ae, _dn, xb in xml_io_mod.iter_fb2_from_file(dup_fb2_zip)]
            self.assertEqual(yielded, [fb2_one, fb2_two])

            # 2. save_book_changes_to_source сохраняет различное содержимое дублирующихся прочих записей
            dup_extra_zip = os.path.join(td, "dup_extra.zip")
            with zipfile.ZipFile(dup_extra_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("book.fb2", fb2_one)
                zf.writestr("note.txt", b"FIRST-NOTE")
                zf.writestr("note.txt", b"SECOND-NOTE")

            data = {
                "path": dup_extra_zip,
                "archive_entry": "book.fb2",
                "display_name": "dup_extra.zip",
                "meta": {"title": "Updated", "last": ""},
                "xml": fb2_one,
            }
            meta_mod.save_book_changes_to_source(data, mutate=False)
            with zipfile.ZipFile(dup_extra_zip, "r") as zf:
                note_payloads = [zf.read(info) for info in zf.infolist() if info.filename == "note.txt"]
            self.assertEqual(note_payloads, [b"FIRST-NOTE", b"SECOND-NOTE"])

            # 3. patch_epub_title_classes читает записи EPUB по ZipInfo
            dup_epub = os.path.join(td, "dup.epub")
            with zipfile.ZipFile(dup_epub, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("mimetype", b"application/epub+zip", compress_type=zipfile.ZIP_STORED)
                zf.writestr("extra.txt", b"ALPHA")
                zf.writestr("extra.txt", b"BETA")
            self.assertTrue(conv_mod.patch_epub_title_classes(dup_epub, {}))
            with zipfile.ZipFile(dup_epub, "r") as zf:
                extra_payloads = [zf.read(info) for info in zf.infolist() if info.filename == "extra.txt"]
            self.assertEqual(extra_payloads, [b"ALPHA", b"BETA"])


if __name__ == "__main__":
    unittest.main()
