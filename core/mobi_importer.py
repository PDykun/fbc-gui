"""Встроенный импортёр DRM-free MOBI / PRC / AZW / AZW3 (KF8) -> FB2 2.1 XML без внешних зависимостей."""

from __future__ import annotations

import base64
import re
import struct
import xml.etree.ElementTree as ET

from core.doc_common import (
    _build_fb2_shell,
    _infer_author_title_from_filename,
)
from core.epub_importer import (
    _clean_text,
    _convert_image_for_fb2,
    _fb2_tag,
    _normalize_lang,
    _split_person_name,
)
from core.fb2.common import XLINK_NS
from core.fb2.xml_io import serialize_fb2_root
from core.fb2_genres import normalize_genre_list
from core.mobi_container import (
    _ISBN_PREFIX_RE as _ISBN_PREFIX_RE,
)
from core.mobi_container import (
    _MAX_MOBI_FILE_BYTES as _MAX_MOBI_FILE_BYTES,
)
from core.mobi_container import (
    _MAX_TEXT_DECOMPRESSED_BYTES as _MAX_TEXT_DECOMPRESSED_BYTES,
)
from core.mobi_container import (
    _MOBI_LANG_MAP as _MOBI_LANG_MAP,
)
from core.mobi_container import (
    _VALID_PDB_TYPES as _VALID_PDB_TYPES,
)
from core.mobi_container import (
    MobiDrmError as MobiDrmError,
)
from core.mobi_container import (
    MobiError as MobiError,
)
from core.mobi_container import (
    _decode_mobi_text_bytes as _decode_mobi_text_bytes,
)
from core.mobi_container import (
    _decompress_palmdoc as _decompress_palmdoc,
)
from core.mobi_container import (
    _detect_image_mime as _detect_image_mime,
)
from core.mobi_container import (
    _get_trailing_size as _get_trailing_size,
)
from core.mobi_container import (
    _parse_exth as _parse_exth,
)
from core.mobi_container import (
    _parse_mobi_header as _parse_mobi_header,
)
from core.mobi_container import (
    _parse_palmdb as _parse_palmdb,
)
from core.mobi_container import (
    _read_mobi_file_limited as _read_mobi_file_limited,
)
from core.mobi_container import (
    _strip_trailing_entries as _strip_trailing_entries,
)
from core.mobi_container import (
    detect_mobi_format_badge as detect_mobi_format_badge,
)
from core.mobi_html_parser import (
    _KINDLE_EMBED_RE as _KINDLE_EMBED_RE,
)
from core.mobi_html_parser import (
    _MobiHtmlToFb2Parser as _MobiHtmlToFb2Parser,
)

_MAX_IMAGES_TOTAL_BYTES = 80 * 1024 * 1024
_MAX_HUFF_DEPTH = 32
_MAX_CDIC_CODE_LEN = 16
_MAX_HUFF_DICTIONARY_ENTRIES = 65536
_MAX_HUFF_DICTIONARY_BYTES = 16 * 1024 * 1024

_NON_IMAGE_MAGICS = (
    b"FLIS",
    b"FCIS",
    b"FDST",
    b"INDX",
    b"DATP",
    b"BOUNDARY",
    b"RESC",
    b"FONT",
    b"CRES",
    b"CONT",
    b"CMET",
    b"AUDI",
    b"VIDE",
    b"\xe9\x8e\r\n",
)

_HTML_TAG_HINT_RE = re.compile(r"<(?:html|body|p|div|br|h[1-6]|mbp:pagebreak)\b", re.IGNORECASE)


class _HuffCdicDecoder:
    """Декодер сжатия HUFF/CDIC (compression == 17480)."""

    def __init__(self, huff_rec: bytes, cdic_recs: list[bytes]):
        if len(huff_rec) < 24 or huff_rec[:4] != b"HUFF":
            raise MobiError("Invalid HUFF header")
        off1, off2 = struct.unpack(">II", huff_rec[8:16])
        if off1 + 1024 > len(huff_rec) or off2 + 256 > len(huff_rec):
            raise MobiError("Truncated HUFF tables")

        dict1_raw = struct.unpack(">256I", huff_rec[off1 : off1 + 1024])
        self.dict1: list[tuple[int, int, int]] = []
        for v in dict1_raw:
            codelen = v & 0x1F
            term = v & 0x80
            maxcode = v >> 8
            if codelen == 0:
                self.dict1.append((0, 0, 0))
            else:
                if not term:
                    maxcode = ((maxcode + 1) << (32 - codelen)) - 1
                self.dict1.append((codelen, term, maxcode))

        dict2_raw = struct.unpack(">64I", huff_rec[off2 : off2 + 256])
        self.mincode: list[int] = [0]
        self.maxcode: list[int] = [0]
        for idx in range(32):
            codelen = idx + 1
            mn = dict2_raw[idx * 2]
            mx = dict2_raw[idx * 2 + 1]
            self.mincode.append(mn << (32 - codelen))
            self.maxcode.append(((mx + 1) << (32 - codelen)) - 1)

        self.dictionary: list[tuple[bytes, int]] = []
        self.code_length = 0
        dict_total_bytes = 0
        for cdic in cdic_recs:
            if len(cdic) < 16 or cdic[:4] != b"CDIC":
                raise MobiError("Invalid CDIC header")
            phrases_count, code_len = struct.unpack(">II", cdic[8:16])
            if not (0 < code_len <= _MAX_CDIC_CODE_LEN):
                raise MobiError(
                    f"Invalid CDIC code_len: {code_len} (expected 1..{_MAX_CDIC_CODE_LEN})"
                )
            if phrases_count > _MAX_HUFF_DICTIONARY_ENTRIES:
                raise MobiError(
                    f"CDIC phrases_count exceeds safety limit ({_MAX_HUFF_DICTIONARY_ENTRIES}): {phrases_count}"
                )
            if not self.code_length:
                self.code_length = code_len
            remaining_slots = _MAX_HUFF_DICTIONARY_ENTRIES - len(self.dictionary)
            if remaining_slots <= 0:
                raise MobiError("HUFF/CDIC dictionary entry limit exceeded")
            n_entries = min(1 << code_len, max(0, phrases_count - len(self.dictionary)), remaining_slots)
            for j in range(n_entries):
                pos = 16 + j * 2
                if pos + 2 > len(cdic):
                    break
                off = struct.unpack(">H", cdic[pos : pos + 2])[0]
                entry_pos = 16 + off
                if entry_pos + 2 > len(cdic):
                    self.dictionary.append((b"", 1))
                    continue
                blen = struct.unpack(">H", cdic[entry_pos : entry_pos + 2])[0]
                length = blen & 0x7FFF
                flag = blen & 0x8000
                slice_bytes = cdic[entry_pos + 2 : entry_pos + 2 + length]
                dict_total_bytes += len(slice_bytes)
                if dict_total_bytes > _MAX_HUFF_DICTIONARY_BYTES:
                    raise MobiError("HUFF/CDIC dictionary byte size limit exceeded")
                self.dictionary.append((slice_bytes, flag))
        self._dict_total_bytes = dict_total_bytes

    def unpack(self, data: bytes, *, depth: int = 0, max_out: int = _MAX_TEXT_DECOMPRESSED_BYTES) -> bytes:
        if depth > _MAX_HUFF_DEPTH:
            raise MobiError("HUFF/CDIC recursion depth limit exceeded")
        bits_left = len(data) * 8
        padded = data + b"\x00\x00\x00\x00\x00\x00\x00\x00"
        pos = 0
        x = struct.unpack(">Q", padded[0:8])[0]
        n = 32
        out = bytearray()

        while True:
            if n <= 0:
                pos += 4
                if pos + 8 <= len(padded):
                    x = struct.unpack(">Q", padded[pos : pos + 8])[0]
                else:
                    x = 0
                n += 32

            code = (x >> n) & 0xFFFFFFFF
            codelen, term, maxcode = self.dict1[code >> 24]
            if not term:
                while codelen < 32 and code < self.mincode[codelen]:
                    codelen += 1
                maxcode = self.maxcode[codelen]
            if codelen <= 0:
                break

            n -= codelen
            bits_left -= codelen
            if bits_left < 0:
                break

            r = (maxcode - code) >> (32 - codelen)
            if not (0 <= r < len(self.dictionary)):
                break
            slice_bytes, flag = self.dictionary[r]
            if not flag:
                remaining = max_out - len(out)
                if remaining < 0:
                    raise MobiError("Decompressed HUFF/CDIC text exceeds safety size limit")
                expanded = self.unpack(slice_bytes, depth=depth + 1, max_out=remaining)
                self._dict_total_bytes += len(expanded) - len(slice_bytes)
                if self._dict_total_bytes > _MAX_HUFF_DICTIONARY_BYTES:
                    raise MobiError("HUFF/CDIC dictionary byte size limit exceeded")
                self.dictionary[r] = (expanded, 1)
                slice_bytes = expanded
            out.extend(slice_bytes)
            if len(out) > max_out:
                raise MobiError("Decompressed HUFF/CDIC text exceeds safety size limit")

        return bytes(out)


def _extract_raw_text_stream(records: list[bytes], hdr: dict) -> bytes:
    compression = hdr["compression"]
    rec_count = min(hdr["record_count"], max(0, len(records) - 1))
    extra_flags = hdr["extra_data_flags"]

    huff_decoder = None
    if compression == 17480:
        h_idx = hdr["huff_record_index"]
        h_cnt = hdr["huff_record_count"]
        if h_idx is None or h_cnt < 2 or h_idx + h_cnt > len(records):
            raise MobiError("Missing HUFF/CDIC dictionary records")
        huff_decoder = _HuffCdicDecoder(records[h_idx], records[h_idx + 1 : h_idx + h_cnt])
    elif compression not in (1, 2):
        raise MobiError(f"Unsupported MOBI compression type: {compression}")

    chunks: list[bytes] = []
    total_len = 0
    for idx in range(1, 1 + rec_count):
        rec = _strip_trailing_entries(records[idx], extra_flags)
        if not rec:
            continue
        if compression == 1:
            dec = rec
        elif compression == 2:
            dec = _decompress_palmdoc(rec, max_out=_MAX_TEXT_DECOMPRESSED_BYTES - total_len)
        else:
            dec = huff_decoder.unpack(rec, max_out=_MAX_TEXT_DECOMPRESSED_BYTES - total_len)
        chunks.append(dec)
        total_len += len(dec)
        if total_len > _MAX_TEXT_DECOMPRESSED_BYTES:
            raise MobiError("Decompressed MOBI text exceeds safety size limit")

    raw_text = b"".join(chunks)

    # Для чистого KF8/AZW3: если присутствует таблица FDST, берём только поток 0 (основной HTML без CSS-потоков)
    fdst_idx = hdr.get("fdst_index")
    if fdst_idx is not None and 0 <= fdst_idx < len(records):
        fdst = records[fdst_idx]
        if len(fdst) >= 20 and fdst[:4] == b"FDST":
            num_flows = struct.unpack(">I", fdst[8:12])[0]
            if num_flows >= 1:
                f0_start, f0_end = struct.unpack(">II", fdst[12:20])
                if 0 <= f0_start < f0_end <= len(raw_text):
                    raw_text = raw_text[f0_start:f0_end]

    return raw_text


def mobi_to_fb2_bytes(filepath: str) -> bytes:
    """Конвертирует DRM-free файл .mobi / .prc / .azw / .azw3 в байты FB2 2.1 XML."""
    data = _read_mobi_file_limited(filepath)
    db_name, _pdb_type, _pdb_creator, records = _parse_palmdb(data)
    hdr = _parse_mobi_header(records[0])
    exth = hdr.get("exth") or {}

    raw_text = _extract_raw_text_stream(records, hdr)
    text_str = _decode_mobi_text_bytes(raw_text, hdr)

    # Собираем карту встроенных изображений (0-based индекс от first_image_index)
    first_img_idx = hdr.get("first_image_index")
    image_records: dict[int, tuple[bytes, str]] = {}
    if first_img_idx is not None and 0 < first_img_idx < len(records):
        total_img_bytes = 0
        for rel_idx, rec in enumerate(records[first_img_idx:]):
            if not rec or any(rec.startswith(magic) for magic in _NON_IMAGE_MAGICS):
                continue
            mime = _detect_image_mime(rec)
            if not mime:
                continue
            if total_img_bytes + len(rec) > _MAX_IMAGES_TOTAL_BYTES:
                break
            image_records[rel_idx] = (rec, mime)
            total_img_bytes += len(rec)

    fallback_authors, fallback_title = _infer_author_title_from_filename(filepath)
    authors = [_split_person_name(a) for a in exth.get("authors") or [] if a.strip()] or fallback_authors
    title = exth.get("title") or hdr.get("full_name") or db_name or fallback_title
    lang = exth.get("lang") or hdr.get("lang") or "ru"
    genres = normalize_genre_list(exth.get("subjects") or [])
    annotation = exth.get("annotation") or ""
    publisher = exth.get("publisher") or ""
    isbn = exth.get("isbn") or ""

    fb2, body = _build_fb2_shell(
        title=title,
        authors=authors,
        genres=genres,
        lang=_normalize_lang(lang),
        annotation=annotation,
        publisher=publisher,
        program_used="FBC GUI MOBI Importer",
    )

    # Если есть ISBN — добавляем в <publish-info>
    if isbn:
        desc_el = fb2.find(_fb2_tag("description"))
        if desc_el is not None:
            pub_info = desc_el.find(_fb2_tag("publish-info"))
            if pub_info is None:
                pub_info = ET.SubElement(desc_el, _fb2_tag("publish-info"))
            ET.SubElement(pub_info, _fb2_tag("isbn")).text = isbn

    binaries: dict[str, tuple[str, bytes]] = {}
    idx_to_bid: dict[int, str] = {}

    def _register_image(rel_idx: int, *, preferred_name: str = "") -> str:
        if rel_idx in idx_to_bid:
            return idx_to_bid[rel_idx]
        if rel_idx not in image_records:
            return ""
        raw_img, mime = image_records[rel_idx]
        conv_bytes, conv_mime = _convert_image_for_fb2(raw_img, mime)
        ext = ".png" if conv_mime == "image/png" else ".jpg"
        bid = f"{preferred_name}{ext}" if preferred_name else f"img_{rel_idx + 1}{ext}"
        while bid in binaries:
            bid = f"img_{len(binaries) + 1}{ext}"
        binaries[bid] = (conv_mime, conv_bytes)
        idx_to_bid[rel_idx] = bid
        return bid

    # Обложка из EXTH 201 (cover_offset) или 203 (thumbnail_offset)
    cover_rel = None
    if exth.get("cover_offset") is not None and not exth.get("has_fake_cover"):
        cover_rel = exth["cover_offset"]
    elif exth.get("thumbnail_offset") is not None:
        cover_rel = exth["thumbnail_offset"]

    if cover_rel is not None and cover_rel in image_records:
        cover_bid = _register_image(cover_rel, preferred_name="cover")
        if cover_bid:
            ti_el = fb2.find(f"{_fb2_tag('description')}/{_fb2_tag('title-info')}")
            if ti_el is not None:
                cp_el = ET.SubElement(ti_el, _fb2_tag("coverpage"))
                ET.SubElement(cp_el, _fb2_tag("image"), {f"{{{XLINK_NS}}}href": f"#{cover_bid}"})

    # Преобразуем содержимое (HTML или чистый текст PalmDOC)
    if _HTML_TAG_HINT_RE.search(text_str):
        parser = _MobiHtmlToFb2Parser(body, _register_image)
        parser.feed(text_str)
        parser.close()
        parser.finalize()
        if not (exth.get("title") or hdr.get("full_name")) and _clean_text(parser.html_title):
            bt_el = fb2.find(f"{_fb2_tag('description')}/{_fb2_tag('title-info')}/{_fb2_tag('book-title')}")
            if bt_el is not None:
                bt_el.text = _clean_text(parser.html_title)
    else:
        cur_sec = ET.SubElement(body, _fb2_tag("section"))
        blocks = [b.strip() for b in re.split(r"\n\s*\n+", text_str.replace("\r\n", "\n").replace("\r", "\n")) if b.strip()]
        for blk in blocks:
            line = _clean_text(blk)
            if line:
                ET.SubElement(cur_sec, _fb2_tag("p")).text = line

    if len(body) == 0 or (len(body) == 1 and len(body[0]) == 0):
        if len(body) == 0:
            ET.SubElement(body, _fb2_tag("section"))
        ET.SubElement(body[0], _fb2_tag("p")).text = title

    for bin_id, (mime, raw_bytes) in binaries.items():
        bin_el = ET.SubElement(fb2, _fb2_tag("binary"), {"id": bin_id, "content-type": mime})
        bin_el.text = base64.b64encode(raw_bytes).decode("ascii")

    return serialize_fb2_root(fb2)
