import os
import struct
import tempfile
import unittest

from core.fb2_processor import (
    collect_book_paths,
    detect_source_format,
    extract_cover_from_fb2,
    inspect_fb2,
    iter_fb2_from_file,
    load_book_xml,
    parse_metadata,
    save_book_changes_to_source,
)
from core.mobi_importer import (
    MobiDrmError,
    MobiError,
    _decompress_palmdoc,
    _HuffCdicDecoder,
    _parse_mobi_header,
    _strip_trailing_entries,
    mobi_to_fb2_bytes,
)
from core.watch_folder import is_file_readable_and_ready, is_supported_watch_book
from core.workers import SingleInstanceManager

# Минимальный валидный 1x1 PNG
_TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0"
    b"\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _palmdoc_compress_simple(raw: bytes) -> bytes:
    """Простой PalmDOC-кодировщик (литералы + пробел+ASCII) для детерминированных тестов."""
    out = bytearray()
    i = 0
    n = len(raw)
    while i < n:
        if raw[i] == 0x20 and i + 1 < n and 0x40 <= raw[i + 1] <= 0x7F:
            out.append(raw[i + 1] ^ 0x80)
            i += 2
        elif raw[i] == 0 or (0x09 <= raw[i] <= 0x7F):
            out.append(raw[i])
            i += 1
        else:
            chunk = raw[i : min(n, i + 8)]
            out.append(len(chunk))
            out.extend(chunk)
            i += len(chunk)
    return bytes(out)


def _build_synthetic_mobi(
    filepath: str,
    *,
    html_text: str,
    title: str = "Тестовая книга MOBI",
    author: str = "Братья Гримм",
    publisher: str = "Издательство Сказка",
    isbn: str = "978-5-17-123456-7",
    description: str = "<b>Краткая</b> аннотация книги.",
    subjects: list[str] | None = None,
    lang: str = "ru",
    compression: int = 2,
    encryption_type: int = 0,
    file_version: int = 6,
    encoding_id: int = 65001,
    images: list[bytes] | None = None,
    cover_offset: int | None = None,
    extra_data_flags: int = 0,
    pdb_type: bytes = b"BOOK",
    pdb_creator: bytes = b"MOBI",
    include_mobi_header: bool = True,
) -> str:
    enc = "utf-8" if encoding_id == 65001 else ("cp1251" if encoding_id == 1251 else "cp1252")
    raw_bytes = html_text.encode(enc)
    chunk_size = 4096
    raw_chunks = [raw_bytes[i : i + chunk_size] for i in range(0, len(raw_bytes), chunk_size)] or [b""]

    text_records: list[bytes] = []
    for ch in raw_chunks:
        rec = _palmdoc_compress_simple(ch) if compression == 2 else ch
        if extra_data_flags & 1:
            # Внутренний хвост: 2 байта multibyte overlap (0x01 => (1 & 3) + 1 = 2 байта)
            rec = rec + b"\xcc\x01"
        if extra_data_flags & 2:
            # Внешний хвост: 3-байтная служебная запись (2 байта данных + 1 байт varint=3|0x80)
            rec = rec + b"\xaa\xbb" + bytes([3 | 0x80])
        text_records.append(rec)

    img_list = list(images or [])
    first_image_index = 1 + len(text_records) if img_list else 0xFFFFFFFF

    # Собираем EXTH
    exth_entries: list[tuple[int, bytes]] = []
    if author:
        exth_entries.append((100, author.encode(enc)))
    if publisher:
        exth_entries.append((101, publisher.encode(enc)))
    if description:
        exth_entries.append((103, description.encode(enc)))
    if isbn:
        exth_entries.append((104, isbn.encode(enc)))
    for s in (subjects or ["sf"]):
        exth_entries.append((105, s.encode(enc)))
    if cover_offset is not None:
        exth_entries.append((201, struct.pack(">I", cover_offset)))
        exth_entries.append((202, struct.pack(">I", 0)))
    if title:
        exth_entries.append((503, title.encode(enc)))
    if lang:
        exth_entries.append((524, lang.encode(enc)))

    exth_body = b"".join(struct.pack(">II", t, 8 + len(v)) + v for t, v in exth_entries)
    exth_total = 12 + len(exth_body)
    exth_pad = (4 - (exth_total % 4)) % 4
    exth_bytes = b"EXTH" + struct.pack(">II", exth_total + exth_pad, len(exth_entries)) + exth_body + (b"\x00" * exth_pad)

    # Собираем Record 0
    palmdoc_hdr = struct.pack(">HHIHHHH", compression, 0, len(raw_bytes), len(text_records), 4096, encryption_type, 0)
    if include_mobi_header:
        mobi_len = 232
        mobi_hdr = bytearray(mobi_len)
        mobi_hdr[0:4] = b"MOBI"
        struct.pack_into(">I", mobi_hdr, 4, mobi_len)
        struct.pack_into(">I", mobi_hdr, 8, 2)  # Mobipocket book
        struct.pack_into(">I", mobi_hdr, 12, encoding_id)
        struct.pack_into(">I", mobi_hdr, 20, file_version)
        struct.pack_into(">I", mobi_hdr, 76, 0x19)  # ru locale
        struct.pack_into(">I", mobi_hdr, 92, first_image_index)
        struct.pack_into(">I", mobi_hdr, 112, 0x40)  # EXTH flag
        struct.pack_into(">H", mobi_hdr, 226, extra_data_flags)

        full_name_bytes = title.encode(enc)
        full_name_off = 16 + mobi_len + len(exth_bytes)
        struct.pack_into(">II", mobi_hdr, 68, full_name_off, len(full_name_bytes))
        rec0 = palmdoc_hdr + bytes(mobi_hdr) + exth_bytes + full_name_bytes + b"\x00\x00"
    else:
        rec0 = palmdoc_hdr

    records = [rec0] + text_records + img_list

    # PalmDB header (78 bytes) + record info table (8 * N) + 2-byte gap
    num_records = len(records)
    pdb_name = title.encode("ascii", errors="ignore")[:31].ljust(32, b"\x00")
    pdb_hdr = bytearray(78)
    pdb_hdr[0:32] = pdb_name
    pdb_hdr[60:64] = pdb_type
    pdb_hdr[64:68] = pdb_creator
    struct.pack_into(">H", pdb_hdr, 76, num_records)

    data_offset = 78 + num_records * 8 + 2
    rec_table = bytearray()
    cur_off = data_offset
    for idx, rec in enumerate(records):
        rec_table.extend(struct.pack(">IBBBB", cur_off, 0, (idx >> 16) & 0xFF, (idx >> 8) & 0xFF, idx & 0xFF))
        cur_off += len(rec)

    with open(filepath, "wb") as fh:
        fh.write(pdb_hdr)
        fh.write(rec_table)
        fh.write(b"\x00\x00")
        for rec in records:
            fh.write(rec)

    return filepath


class MobiImporterTests(unittest.TestCase):
    def test_palmdoc_lz77_backreference_and_space_encoding(self):
        # "abc" + backreference(dist=3, len=3 => "abc") + space+'X'
        pair = ((3 << 3) | 0) | 0x8000
        encoded = b"abc" + struct.pack(">H", pair) + bytes([ord("X") ^ 0x80])
        self.assertEqual(_decompress_palmdoc(encoded), b"abcabc X")

    def test_strip_trailing_entries(self):
        payload = b"hello" + b"\xcc\x01" + b"\xaa\xbb" + bytes([3 | 0x80])
        self.assertEqual(_strip_trailing_entries(payload, 0b11), b"hello")

    def test_mobi_prc_double_extension_import_metadata_cover_and_images(self):
        with tempfile.TemporaryDirectory() as tmp:
            prc_path = os.path.join(tmp, "Grimm_Skazki.mobi.prc")
            html = (
                "<html><head><title>HTML Title</title></head><body>"
                "<h1>Сказка первая</h1>"
                "<p>Жили-были <b>король</b> и <i>королева</i>.</p>"
                '<p><img recindex="00002"/></p>'
                "<mbp:pagebreak/>"
                "<h2>Сказка вторая</h2>"
                "<blockquote><p>Мудрая цитата</p></blockquote>"
                "<ul><li>Пункт А</li><li>Пункт Б</li></ul>"
                "</body></html>"
            )
            _build_synthetic_mobi(
                prc_path,
                html_text=html,
                title="Настоящие сказки братьев Гримм",
                author="Якоб Гримм",
                publisher="Подарочное издание",
                isbn="978-5-17-123456-7",
                description="<p>Сборник <b>сказок</b>.</p>",
                subjects=["child_tale"],
                lang="ru",
                compression=2,
                images=[_TINY_PNG, _TINY_PNG],
                cover_offset=0,
                extra_data_flags=0b11,
            )

            self.assertEqual(detect_source_format(prc_path), "MOBI")
            self.assertEqual(collect_book_paths([tmp]), [prc_path])
            self.assertTrue(is_supported_watch_book(prc_path))
            self.assertTrue(is_file_readable_and_ready(prc_path))
            self.assertTrue(SingleInstanceManager._is_allowed_ipc_path(prc_path))

            entries = list(iter_fb2_from_file(prc_path))
            self.assertEqual(len(entries), 1)
            xml_bytes = entries[0][3]
            self.assertEqual(load_book_xml(prc_path), xml_bytes)

            meta = parse_metadata(xml_bytes)
            self.assertEqual(meta["title"], "Настоящие сказки братьев Гримм")
            self.assertEqual(meta["first"], "Якоб")
            self.assertEqual(meta["last"], "Гримм")
            self.assertEqual(meta["publisher"], "Подарочное издание")
            self.assertEqual(meta["isbn"], "978-5-17-123456-7")
            self.assertEqual(meta["annotation"], "Сборник сказок.")
            self.assertEqual(meta["lang"], "ru")

            cover_bytes, cover_mime = extract_cover_from_fb2(xml_bytes)
            self.assertTrue(cover_bytes)
            self.assertIn(cover_mime, ("image/png", "image/jpeg"))

            report = inspect_fb2(xml_bytes)
            self.assertTrue(report["xml_valid_strict"])
            self.assertEqual(report["chapter_count"], 2)
            self.assertGreaterEqual(len(report["images"]), 2)

            with self.assertRaises(RuntimeError):
                save_book_changes_to_source({"path": prc_path, "meta": meta})

    def test_azw3_kf8_badge_and_uncompressed_import(self):
        with tempfile.TemporaryDirectory() as tmp:
            azw3_path = os.path.join(tmp, "book.azw3")
            _build_synthetic_mobi(
                azw3_path,
                html_text="<html><body><h1>Chapter 1</h1><p>KF8 content text.</p></body></html>",
                title="KF8 Novel",
                author="Jane Doe",
                lang="en",
                compression=1,
                file_version=8,
            )
            self.assertEqual(detect_source_format(azw3_path), "AZW3")
            xml_bytes = mobi_to_fb2_bytes(azw3_path)
            meta = parse_metadata(xml_bytes)
            self.assertEqual(meta["title"], "KF8 Novel")
            self.assertEqual(meta["last"], "Doe")
            self.assertIn(b"KF8 content text.", xml_bytes)

    def test_plain_palmdoc_prc_without_mobi_header(self):
        with tempfile.TemporaryDirectory() as tmp:
            prc_path = os.path.join(tmp, "Автор - Старый PalmDOC.prc")
            _build_synthetic_mobi(
                prc_path,
                html_text="Первый абзац текста.\n\nВторой абзац текста.",
                title="PalmDOC",
                compression=2,
                pdb_type=b"TEXt",
                pdb_creator=b"REAd",
                include_mobi_header=False,
            )
            xml_bytes = mobi_to_fb2_bytes(prc_path)
            self.assertIn("Первый абзац текста.".encode(), xml_bytes)
            self.assertIn("Второй абзац текста.".encode(), xml_bytes)

    def test_drm_protected_mobi_raises_mobi_drm_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            drm_path = os.path.join(tmp, "locked.azw")
            _build_synthetic_mobi(
                drm_path,
                html_text="<p>Secret</p>",
                encryption_type=2,
            )
            with self.assertRaises(MobiDrmError):
                mobi_to_fb2_bytes(drm_path)
            with self.assertRaises(MobiDrmError):
                list(iter_fb2_from_file(drm_path))

    def test_non_ebook_prc_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            app_prc = os.path.join(tmp, "palm_app.prc")
            with open(app_prc, "wb") as fh:
                fh.write(b"MyApp".ljust(60, b"\x00") + b"appl" + b"TEST" + b"\x00" * 20)
            self.assertFalse(is_file_readable_and_ready(app_prc))
            with self.assertRaises(MobiError):
                mobi_to_fb2_bytes(app_prc)

    @staticmethod
    def _build_two_bit_huff_cdic(phrases: list[tuple[bytes, bool]], *, code_len: int = 2) -> tuple[bytes, bytes]:
        """Строит валидную пару записей HUFF + CDIC с 2-битными кодами (r = 3 - sym)."""
        off1 = 24
        off2 = off1 + 1024
        huff = bytearray(off2 + 256)
        huff[0:4] = b"HUFF"
        struct.pack_into(">IIIII", huff, 4, 24, off1, off2, 0, 0)
        # dict1: все 256 записей -> codelen=2, term=0, maxcode=3
        entry_val = (3 << 8) | 2
        for i in range(256):
            struct.pack_into(">I", huff, off1 + i * 4, entry_val)
        # dict2: для codelen=2 (idx=1) mincode=0, maxcode=3
        struct.pack_into(">II", huff, off2 + 1 * 8, 0, 3)

        n = len(phrases)
        offsets_table = bytearray(n * 2)
        blob = bytearray()
        base_rel = n * 2
        for idx, (text_bytes, is_leaf) in enumerate(phrases):
            struct.pack_into(">H", offsets_table, idx * 2, base_rel + len(blob))
            blen = len(text_bytes) | (0x8000 if is_leaf else 0)
            blob.extend(struct.pack(">H", blen))
            blob.extend(text_bytes)

        cdic = b"CDIC" + struct.pack(">III", 16, n, code_len) + bytes(offsets_table) + bytes(blob)
        return bytes(huff), cdic

    def test_huff_cdic_decoder_valid_leaf_and_recursive_phrases(self):
        # 2-битный код s -> индекс словаря r = 3 - s:
        # s=3 (11) -> r=0 ("Hello "), s=2 (10) -> r=1 ("HUFF"), s=1 (01) -> r=2 ("!"), s=0 (00) -> r=3 (составная)
        # Составная фраза r=3: s=3,2,1,2 => 0b11_10_01_10 = 0xE6 -> "Hello HUFF!HUFF"
        huff_rec, cdic_rec = self._build_two_bit_huff_cdic([
            (b"Hello ", True),
            (b"HUFF", True),
            (b"!", True),
            (bytes([0b11100110]), False),
        ])
        dec = _HuffCdicDecoder(huff_rec, [cdic_rec])
        # Декодируем: r=0 ("Hello "), r=1 ("HUFF"), r=2 ("!"), r=3 ("Hello HUFF!HUFF")
        # s = 3, 2, 1, 0 => 0b11_10_01_00 = 0xE4
        self.assertEqual(dec.unpack(bytes([0b11100100])), b"Hello HUFF!Hello HUFF!HUFF")

    def test_huff_cdic_decoder_bounds_and_recursion_guards(self):
        huff_rec, _ = self._build_two_bit_huff_cdic([(b"A", True)])

        # Невалидный заголовок HUFF / усечённые таблицы
        with self.assertRaises(MobiError):
            _HuffCdicDecoder(b"BAD!" + b"\x00" * 30, [])
        with self.assertRaises(MobiError):
            _HuffCdicDecoder(b"HUFF" + struct.pack(">III", 24, 24, 2000) + b"\x00" * 16, [])

        # Граничные code_len: 0 и > 16 отклоняются; 16 допустим
        for bad_len in (0, 17, 31, 0xFFFFFFFF):
            bad_cdic = b"CDIC" + struct.pack(">III", 16, 1, bad_len) + b"\x00" * 16
            with self.assertRaises(MobiError, msg=f"code_len={bad_len}"):
                _HuffCdicDecoder(huff_rec, [bad_cdic])

        ok_cdic_16 = b"CDIC" + struct.pack(">III", 16, 1, 16) + struct.pack(">HH", 2, 0x8001) + b"Z"
        dec_16 = _HuffCdicDecoder(huff_rec, [ok_cdic_16])
        self.assertEqual(dec_16.dictionary, [(b"Z", 0x8000)])

        # Бесконечная рекурсия в словаре (r=3 ссылается на саму себя: s=0 => 0b00000000) останавливается по _MAX_HUFF_DEPTH
        huff_loop, cdic_loop = self._build_two_bit_huff_cdic([
            (b"A", True),
            (b"B", True),
            (b"C", True),
            (bytes([0b00000000]), False),
        ])
        dec_loop = _HuffCdicDecoder(huff_loop, [cdic_loop])
        with self.assertRaises(MobiError):
            dec_loop.unpack(bytes([0b00000000]))

        # Ограничение max_out при распаковке
        huff_big, cdic_big = self._build_two_bit_huff_cdic([
            (b"X" * 100, True),
            (b"Y", True),
            (b"Z", True),
            (b"W", True),
        ])
        dec_big = _HuffCdicDecoder(huff_big, [cdic_big])
        with self.assertRaises(MobiError):
            dec_big.unpack(bytes([0b11111111]), max_out=150)

    def test_kf8_fdst_extracts_flow_zero_and_handles_invalid_fdst_and_kf8_boundary(self):
        with tempfile.TemporaryDirectory() as tmp:
            html_flow = b"<html><body><h1>KF8 Chapter</h1><p>Primary HTML flow.</p></body></html>"
            css_flow = b"body { color: red; font-family: serif; } /* CSS_FLOW_MARKER */"
            combined = html_flow + css_flow

            def _write_kf8_with_fdst(
                path: str,
                *,
                fdst_record: bytes,
                kf8_boundary: int | None = None,
                extra_records: list[bytes] | None = None,
            ) -> None:
                exth_entries = [
                    (100, b"Author KF8"),
                    (503, b"KF8 FDST Book"),
                    (524, b"en"),
                ]
                if kf8_boundary is not None:
                    exth_entries.append((121, struct.pack(">I", kf8_boundary)))
                exth_body = b"".join(struct.pack(">II", t, 8 + len(v)) + v for t, v in exth_entries)
                exth_total = 12 + len(exth_body)
                exth_pad = (4 - (exth_total % 4)) % 4
                exth_bytes = (
                    b"EXTH" + struct.pack(">II", exth_total + exth_pad, len(exth_entries))
                    + exth_body + (b"\x00" * exth_pad)
                )

                text_rec = combined
                fdst_idx = 2  # rec0=0, text=1, fdst=2
                palmdoc_hdr = struct.pack(">HHIHHHH", 1, 0, len(text_rec), 1, 4096, 0, 0)
                mobi_len = 232
                mobi_hdr = bytearray(mobi_len)
                mobi_hdr[0:4] = b"MOBI"
                struct.pack_into(">I", mobi_hdr, 4, mobi_len)
                struct.pack_into(">I", mobi_hdr, 8, 2)
                struct.pack_into(">I", mobi_hdr, 12, 65001)
                struct.pack_into(">I", mobi_hdr, 20, 8)  # KF8
                struct.pack_into(">I", mobi_hdr, 92, 2)  # first_image_index points at FDST/extra to verify magic skip
                struct.pack_into(">I", mobi_hdr, 112, 0x40)  # EXTH
                struct.pack_into(">I", mobi_hdr, 176, fdst_idx)  # rec0[192:196] -> fdst_index
                rec0 = palmdoc_hdr + bytes(mobi_hdr) + exth_bytes

                records = [rec0, text_rec, fdst_record] + list(extra_records or [])
                pdb_hdr = bytearray(78)
                pdb_hdr[0:32] = b"KF8Test".ljust(32, b"\x00")
                pdb_hdr[60:64] = b"BOOK"
                pdb_hdr[64:68] = b"MOBI"
                struct.pack_into(">H", pdb_hdr, 76, len(records))

                cur_off = 78 + len(records) * 8 + 2
                rec_table = bytearray()
                for idx, rec in enumerate(records):
                    rec_table.extend(struct.pack(">IBBBB", cur_off, 0, (idx >> 16) & 0xFF, (idx >> 8) & 0xFF, idx & 0xFF))
                    cur_off += len(rec)
                with open(path, "wb") as fh:
                    fh.write(pdb_hdr)
                    fh.write(rec_table)
                    fh.write(b"\x00\x00")
                    for rec in records:
                        fh.write(rec)

            # 1. Валидный FDST (2 потока: HTML + CSS) + EXTH 121 (kf8_boundary) + запись BOUNDARY
            valid_fdst = (
                b"FDST"
                + struct.pack(">II", 12, 2)
                + struct.pack(">II", 0, len(html_flow))
                + struct.pack(">II", len(html_flow), len(combined))
            )
            kf8_ok = os.path.join(tmp, "valid_kf8.azw3")
            _write_kf8_with_fdst(kf8_ok, fdst_record=valid_fdst, kf8_boundary=3, extra_records=[b"BOUNDARY", _TINY_PNG])

            with open(kf8_ok, "rb") as fh:
                raw_data = fh.read()
            rec0_off = struct.unpack(">I", raw_data[78:82])[0]
            rec1_off = struct.unpack(">I", raw_data[86:90])[0]
            hdr = _parse_mobi_header(raw_data[rec0_off:rec1_off])
            self.assertEqual(hdr["fdst_index"], 2)
            self.assertEqual(hdr["exth"]["kf8_boundary"], 3)

            fb2_bytes = mobi_to_fb2_bytes(kf8_ok)
            self.assertIn(b"Primary HTML flow.", fb2_bytes)
            self.assertNotIn(b"CSS_FLOW_MARKER", fb2_bytes)

            # 2. Невалидный FDST (выход за пределы raw_text) и EXTH 121 == 0xFFFFFFFF -> безопасный fallback
            oob_fdst = b"FDST" + struct.pack(">II", 12, 1) + struct.pack(">II", 0, len(combined) + 500)
            kf8_oob = os.path.join(tmp, "oob_kf8.azw3")
            _write_kf8_with_fdst(kf8_oob, fdst_record=oob_fdst, kf8_boundary=0xFFFFFFFF)

            with open(kf8_oob, "rb") as fh:
                raw_oob = fh.read()
            rec0_o = struct.unpack(">I", raw_oob[78:82])[0]
            rec1_o = struct.unpack(">I", raw_oob[86:90])[0]
            hdr_oob = _parse_mobi_header(raw_oob[rec0_o:rec1_o])
            self.assertIsNone(hdr_oob["exth"]["kf8_boundary"])

            fb2_oob = mobi_to_fb2_bytes(kf8_oob)
            self.assertIn(b"Primary HTML flow.", fb2_oob)


    def test_mobi_malformed_html_recovery_and_stdlib_fallback(self):
        from unittest.mock import patch

        malformed_html = (
            "<html><head><title>Broken MOBI</title><style>p { color: red; }</style></head><body>"
            "<h1>Глава 1</h1>"
            "<p>Первый абзац с <b>незакрытым жирным и <i>курсивом"
            "<p>Второй абзац уже обычным текстом.</p>"
            "<mbp:pagebreak/>"
            "<h2>Глава 2</h2>"
            "<table><tr><td>Ячейка 1<td>Ячейка 2</table>"
            "</body></html>"
        )
        with tempfile.TemporaryDirectory() as tmp:
            mobi_path = os.path.join(tmp, "malformed.mobi")
            _build_synthetic_mobi(
                mobi_path,
                html_text=malformed_html,
                title="",
                author="Тест Автор",
                lang="ru",
            )
            fb2_lxml = mobi_to_fb2_bytes(mobi_path)
            rep_lxml = inspect_fb2(fb2_lxml)
            self.assertTrue(rep_lxml["xml_valid_strict"])
            self.assertEqual(rep_lxml["chapter_count"], 2)
            self.assertIn("Второй абзац уже обычным текстом.".encode(), fb2_lxml)
            self.assertIn("Ячейка 2".encode(), fb2_lxml)

            # Проверяем graceful degradation при HAS_LXML=False (stdlib HTMLParser)
            with patch("core.mobi_html_parser.HAS_LXML", False):
                fb2_stdlib = mobi_to_fb2_bytes(mobi_path)
            rep_stdlib = inspect_fb2(fb2_stdlib)
            self.assertTrue(rep_stdlib["xml_valid_strict"])
            self.assertEqual(rep_stdlib["chapter_count"], 2)
            self.assertIn("Второй абзац уже обычным текстом.".encode(), fb2_stdlib)


if __name__ == "__main__":
    unittest.main()
