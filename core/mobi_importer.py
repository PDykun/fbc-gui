"""Встроенный импортёр DRM-free MOBI / PRC / AZW / AZW3 (KF8) -> FB2 2.1 XML без внешних зависимостей."""

from __future__ import annotations

import base64
import os
import re
import struct
import xml.etree.ElementTree as ET
from html.parser import HTMLParser

from core.doc_importer import (
    _append_text_to_fb2_el,
    _build_fb2_shell,
    _infer_author_title_from_filename,
)
from core.epub_importer import (
    _XML_INVALID_CHARS_RE,
    _clean_text,
    _convert_image_for_fb2,
    _fb2_tag,
    _normalize_lang,
    _split_person_name,
    _strip_html_tags,
)
from core.fb2.common import XLINK_NS, normalize_isbn
from core.fb2.xml_io import serialize_fb2_root
from core.fb2_genres import normalize_genre_list

_MAX_MOBI_FILE_BYTES = 150 * 1024 * 1024
_MAX_TEXT_DECOMPRESSED_BYTES = 64 * 1024 * 1024
_MAX_IMAGES_TOTAL_BYTES = 80 * 1024 * 1024
_MAX_HUFF_DEPTH = 32
_MAX_CDIC_CODE_LEN = 16
_MAX_HUFF_DICTIONARY_ENTRIES = 65536
_MAX_HUFF_DICTIONARY_BYTES = 16 * 1024 * 1024

_VALID_PDB_TYPES = frozenset({
    (b"BOOK", b"MOBI"),
    (b"TEXt", b"REAd"),
})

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

# Основные языковые коды Mobipocket (младший байт поля locale)
_MOBI_LANG_MAP = {
    0x01: "ar",
    0x04: "zh",
    0x05: "cs",
    0x06: "da",
    0x07: "de",
    0x08: "el",
    0x09: "en",
    0x0A: "es",
    0x0B: "fi",
    0x0C: "fr",
    0x0D: "he",
    0x0E: "hu",
    0x10: "it",
    0x11: "ja",
    0x12: "ko",
    0x13: "nl",
    0x14: "no",
    0x15: "pl",
    0x16: "pt",
    0x18: "ro",
    0x19: "ru",
    0x1D: "sv",
    0x1F: "tr",
    0x22: "uk",
    0x23: "be",
}

_ISBN_PREFIX_RE = re.compile(r"^(?:urn:)?isbn\s*[:\s]*", re.IGNORECASE)
_HTML_TAG_HINT_RE = re.compile(r"<(?:html|body|p|div|br|h[1-6]|mbp:pagebreak)\b", re.IGNORECASE)
_KINDLE_EMBED_RE = re.compile(r"kindle:embed:([0-9a-vA-V]+)", re.IGNORECASE)


class MobiError(RuntimeError):
    """Общая ошибка разбора файла MOBI / PRC / AZW / AZW3."""


class MobiDrmError(MobiError):
    """Файл MOBI / PRC / AZW / AZW3 защищён DRM-шифрованием."""


# ---------------------------------------------------------------------------
# Низкоуровневый разбор PalmDB / PalmDOC / MOBI / EXTH
# ---------------------------------------------------------------------------

def _read_mobi_file_limited(filepath: str) -> bytes:
    if not filepath or not os.path.isfile(filepath):
        raise MobiError(f"MOBI file not found: {filepath}")
    size = os.path.getsize(filepath)
    if size < 78:
        raise MobiError(f"File is too small to be a PalmDB/MOBI ebook: {filepath}")
    if size > _MAX_MOBI_FILE_BYTES:
        raise MobiError(f"MOBI file exceeds size limit ({_MAX_MOBI_FILE_BYTES} bytes): {filepath}")
    with open(filepath, "rb") as fh:
        data = fh.read(_MAX_MOBI_FILE_BYTES + 1)
    if len(data) > _MAX_MOBI_FILE_BYTES:
        raise MobiError(f"MOBI file exceeds size limit ({_MAX_MOBI_FILE_BYTES} bytes): {filepath}")
    return data


def _parse_palmdb(data: bytes) -> tuple[str, bytes, bytes, list[bytes]]:
    """Разбирает контейнер PalmDB и возвращает (db_name, pdb_type, pdb_creator, records)."""
    if len(data) < 78:
        raise MobiError("Truncated PalmDB header")
    raw_name = data[:32].split(b"\x00", 1)[0]
    db_name = raw_name.decode("utf-8", errors="ignore").strip() or raw_name.decode("latin1", errors="ignore").strip()
    pdb_type = data[60:64]
    pdb_creator = data[64:68]
    if (pdb_type, pdb_creator) not in _VALID_PDB_TYPES:
        raise MobiError(f"Unsupported PalmDB type/creator: {pdb_type!r}/{pdb_creator!r}")

    num_records = struct.unpack(">H", data[76:78])[0]
    if num_records < 2:
        raise MobiError(f"Invalid PalmDB record count: {num_records}")

    table_end = 78 + num_records * 8
    if table_end > len(data):
        raise MobiError("Truncated PalmDB record offset table")

    offsets = [
        struct.unpack(">I", data[78 + i * 8 : 78 + i * 8 + 4])[0]
        for i in range(num_records)
    ]

    file_len = len(data)
    records: list[bytes] = []
    for i, start in enumerate(offsets):
        end = offsets[i + 1] if i + 1 < num_records else file_len
        if start > file_len:
            records.append(b"")
            continue
        if end < start or end > file_len:
            end = file_len
        records.append(data[start:end])

    return db_name, pdb_type, pdb_creator, records


def _get_trailing_size(data: bytes) -> int:
    """Читает обратно-кодированное 7-битное число длины служебного хвоста записи MOBI."""
    pos = len(data) - 1
    size = 0
    shift = 0
    while pos >= 0:
        b = data[pos]
        size |= (b & 0x7F) << shift
        shift += 7
        pos -= 1
        if (b & 0x80) != 0 or shift >= 28:
            break
    return size


def _strip_trailing_entries(record: bytes, extra_data_flags: int) -> bytes:
    """Удаляет служебные хвосты записи (extra_data_flags) перед декомпрессией текста."""
    if not extra_data_flags or not record:
        return record
    data = record
    flags = extra_data_flags >> 1
    while flags:
        if flags & 1:
            if not data:
                break
            sz = _get_trailing_size(data)
            if 0 < sz <= len(data):
                data = data[:-sz]
            else:
                break
        flags >>= 1
    if (extra_data_flags & 1) and data:
        mb_overlap = (data[-1] & 0x03) + 1
        if mb_overlap <= len(data):
            data = data[:-mb_overlap]
    return data


def _decompress_palmdoc(data: bytes, max_out: int = _MAX_TEXT_DECOMPRESSED_BYTES) -> bytes:
    """Распаковывает PalmDOC LZ77 (compression == 2)."""
    out = bytearray()
    i = 0
    n = len(data)
    while i < n:
        c = data[i]
        i += 1
        if c == 0 or (0x09 <= c <= 0x7F):
            out.append(c)
        elif 0x01 <= c <= 0x08:
            end = min(n, i + c)
            out.extend(data[i:end])
            i = end
        elif 0x80 <= c <= 0xBF:
            if i >= n:
                break
            nxt = data[i]
            i += 1
            pair = ((c << 8) | nxt) & 0x3FFF
            distance = pair >> 3
            length = (pair & 0x07) + 3
            if distance <= 0 or distance > len(out):
                continue
            for _ in range(length):
                out.append(out[-distance])
        else:
            out.append(0x20)
            out.append(c ^ 0x80)
        if len(out) > max_out:
            raise MobiError("Decompressed MOBI text exceeds safety size limit")
    return bytes(out)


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


def _detect_image_mime(raw: bytes) -> str:
    if len(raw) < 12:
        return ""
    if raw[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if raw[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if raw[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp"
    if raw[:2] == b"BM" and len(raw) >= 54:
        return "image/bmp"
    return ""


def _parse_exth(rec0: bytes, exth_offset: int, encoding: str) -> dict:
    info: dict = {
        "authors": [],
        "publisher": "",
        "annotation": "",
        "isbn": "",
        "subjects": [],
        "title": "",
        "lang": "",
        "cover_offset": None,
        "has_fake_cover": False,
        "thumbnail_offset": None,
        "kf8_boundary": None,
    }
    if exth_offset + 12 > len(rec0) or rec0[exth_offset : exth_offset + 4] != b"EXTH":
        return info

    count = struct.unpack(">I", rec0[exth_offset + 8 : exth_offset + 12])[0]
    pos = exth_offset + 12

    def _dec(raw_val: bytes) -> str:
        for enc in (encoding, "utf-8", "cp1251", "cp1252"):
            try:
                return _clean_text(raw_val.decode(enc))
            except (LookupError, UnicodeDecodeError):
                continue
        return _clean_text(raw_val.decode("utf-8", errors="replace"))

    for _ in range(min(count, 2048)):
        if pos + 8 > len(rec0):
            break
        rec_type, rec_len = struct.unpack(">II", rec0[pos : pos + 8])
        if rec_len < 8 or pos + rec_len > len(rec0):
            break
        val = rec0[pos + 8 : pos + rec_len]
        pos += rec_len

        if rec_type == 100:
            author_str = _dec(val)
            if author_str:
                info["authors"].append(author_str)
        elif rec_type == 101 and not info["publisher"]:
            info["publisher"] = _dec(val)
        elif rec_type == 103 and not info["annotation"]:
            info["annotation"] = _strip_html_tags(_dec(val))
        elif rec_type == 104 and not info["isbn"]:
            raw_isbn = _ISBN_PREFIX_RE.sub("", _dec(val)).strip()
            info["isbn"] = normalize_isbn(raw_isbn) or raw_isbn
        elif rec_type == 105:
            subj = _dec(val)
            if subj:
                info["subjects"].append(subj)
        elif rec_type == 121 and len(val) == 4:
            bnd = struct.unpack(">I", val)[0]
            if bnd != 0xFFFFFFFF:
                info["kf8_boundary"] = bnd
        elif rec_type == 201 and len(val) == 4:
            off = struct.unpack(">I", val)[0]
            if off != 0xFFFFFFFF:
                info["cover_offset"] = off
        elif rec_type == 202 and len(val) == 4:
            info["has_fake_cover"] = struct.unpack(">I", val)[0] == 1
        elif rec_type == 203 and len(val) == 4:
            off = struct.unpack(">I", val)[0]
            if off != 0xFFFFFFFF:
                info["thumbnail_offset"] = off
        elif rec_type == 503 and not info["title"]:
            info["title"] = _dec(val)
        elif rec_type == 524 and not info["lang"]:
            info["lang"] = _dec(val)

    return info


def _parse_mobi_header(rec0: bytes) -> dict:
    if len(rec0) < 16:
        raise MobiError("Truncated PalmDOC header in record 0")
    compression, _unused, text_length, record_count, record_size, encryption_type = struct.unpack(
        ">HHIHHH", rec0[:14]
    )
    if encryption_type != 0:
        raise MobiDrmError(f"MOBI/AZW file is protected with DRM (encryption_type={encryption_type})")

    hdr = {
        "compression": compression,
        "text_length": text_length,
        "record_count": record_count,
        "record_size": record_size,
        "encryption_type": encryption_type,
        "has_mobi": False,
        "mobi_header_len": 0,
        "text_encoding_id": 65001,
        "encoding": "utf-8",
        "file_version": 0,
        "full_name": "",
        "lang": "",
        "first_image_index": None,
        "huff_record_index": None,
        "huff_record_count": 0,
        "extra_data_flags": 0,
        "fdst_index": None,
        "exth": {},
    }

    if len(rec0) >= 24 and rec0[16:20] == b"MOBI":
        hdr["has_mobi"] = True
        mobi_len = struct.unpack(">I", rec0[20:24])[0]
        hdr["mobi_header_len"] = mobi_len
        if len(rec0) >= 32:
            enc_id = struct.unpack(">I", rec0[28:32])[0]
            hdr["text_encoding_id"] = enc_id
            if enc_id == 65001:
                hdr["encoding"] = "utf-8"
            elif enc_id == 1251:
                hdr["encoding"] = "cp1251"
            elif enc_id == 1252:
                hdr["encoding"] = "cp1252"
            else:
                hdr["encoding"] = "utf-8"
        if len(rec0) >= 40:
            hdr["file_version"] = struct.unpack(">I", rec0[36:40])[0]
        if len(rec0) >= 92:
            fn_off, fn_len = struct.unpack(">II", rec0[84:92])
            if fn_len > 0 and fn_off + fn_len <= len(rec0):
                raw_fn = rec0[fn_off : fn_off + fn_len]
                for enc in (hdr["encoding"], "utf-8", "cp1251", "cp1252"):
                    try:
                        hdr["full_name"] = _clean_text(raw_fn.decode(enc))
                        break
                    except (LookupError, UnicodeDecodeError):
                        continue
        if len(rec0) >= 96:
            locale = struct.unpack(">I", rec0[92:96])[0]
            lang_id = locale & 0xFF
            if lang_id in _MOBI_LANG_MAP:
                hdr["lang"] = _MOBI_LANG_MAP[lang_id]
        if len(rec0) >= 112:
            f_img = struct.unpack(">I", rec0[108:112])[0]
            if f_img != 0xFFFFFFFF:
                hdr["first_image_index"] = f_img
        if len(rec0) >= 120:
            h_idx, h_cnt = struct.unpack(">II", rec0[112:120])
            if h_idx != 0xFFFFFFFF and h_cnt > 0:
                hdr["huff_record_index"] = h_idx
                hdr["huff_record_count"] = h_cnt
        if len(rec0) >= 132:
            exth_flags = struct.unpack(">I", rec0[128:132])[0]
            if exth_flags & 0x40:
                hdr["exth"] = _parse_exth(rec0, 16 + mobi_len, hdr["encoding"])
        if hdr["file_version"] >= 8 and mobi_len >= 180 and len(rec0) >= 196:
            fdst_idx = struct.unpack(">I", rec0[192:196])[0]
            if fdst_idx != 0xFFFFFFFF:
                hdr["fdst_index"] = fdst_idx
        if mobi_len >= 228 and len(rec0) >= 244:
            hdr["extra_data_flags"] = struct.unpack(">H", rec0[242:244])[0]

    return hdr


def detect_mobi_format_badge(filepath: str) -> str:
    """Определяет короткую метку бейджа формата для MOBI/PRC/AZW/AZW3 ('AZW3' или 'MOBI')."""
    low = str(filepath or "").lower()
    if low.endswith(".azw3"):
        return "AZW3"
    if filepath and os.path.isfile(filepath):
        try:
            with open(filepath, "rb") as fh:
                head = fh.read(4096)
            if len(head) >= 86 and (head[60:64], head[64:68]) in _VALID_PDB_TYPES:
                rec0_off = struct.unpack(">I", head[78:82])[0]
                if rec0_off + 40 <= len(head) and head[rec0_off + 16 : rec0_off + 20] == b"MOBI":
                    file_ver = struct.unpack(">I", head[rec0_off + 36 : rec0_off + 40])[0]
                    if file_ver >= 8:
                        return "AZW3"
        except OSError:
            pass
    return "MOBI"


# ---------------------------------------------------------------------------
# Конвертер HTML (Mobipocket / KF8) -> FB2 2.1 XML
# ---------------------------------------------------------------------------

class _MobiHtmlToFb2Parser(HTMLParser):
    """Устойчивый потоковый парсер HTML 3.2/4.0/KF8 в структуру FB2 2.1 без риска XXE."""

    _SKIP_TAGS = frozenset({"head", "style", "script", "noscript", "svg"})
    _HEADING_TAGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})
    _INLINE_MAP = {
        "b": "strong",
        "strong": "strong",
        "i": "emphasis",
        "em": "emphasis",
        "cite": "emphasis",
        "s": "strikethrough",
        "strike": "strikethrough",
        "del": "strikethrough",
        "sup": "sup",
        "sub": "sub",
        "code": "code",
        "tt": "code",
    }

    def __init__(self, body_el: ET.Element, register_image_cb):
        super().__init__(convert_charrefs=True)
        self.body_el = body_el
        self.register_image_cb = register_image_cb
        self.html_title = ""
        self._in_html_title = False
        self._skip_depth = 0

        self.cur_sec = ET.SubElement(self.body_el, _fb2_tag("section"))
        self._cur_block: ET.Element | None = None
        self._inline_stack: list[ET.Element] = []
        self._heading_tag: str | None = None
        self._heading_buf: list[str] = []
        self._cite_el: ET.Element | None = None
        self._list_stack: list[tuple[str, int]] = []
        self._table_el: ET.Element | None = None
        self._tr_el: ET.Element | None = None
        self._cell_el: ET.Element | None = None

    def _active_container(self) -> ET.Element:
        return self._cite_el if self._cite_el is not None else self.cur_sec

    def _close_block(self) -> None:
        if self._cur_block is not None:
            has_img = any(ch.tag.endswith("image") for ch in self._cur_block.iter())
            txt = _clean_text("".join(self._cur_block.itertext()))
            if not txt and not has_img:
                parent = self._active_container()
                if self._cur_block in list(parent):
                    parent.remove(self._cur_block)
            self._cur_block = None
            self._inline_stack.clear()

    def _ensure_block(self) -> ET.Element:
        if self._cell_el is not None:
            return self._cell_el
        if self._cur_block is None:
            self._cur_block = ET.SubElement(self._active_container(), _fb2_tag("p"))
            self._inline_stack.clear()
        return self._cur_block

    def _new_section(self) -> None:
        self._close_block()
        self._cite_el = None
        if len(self.cur_sec) > 0:
            self.cur_sec = ET.SubElement(self.body_el, _fb2_tag("section"))

    def _resolve_img_index(self, attrs_dict: dict[str, str]) -> int | None:
        recidx = attrs_dict.get("recindex") or attrs_dict.get("mediarecindex")
        if recidx and recidx.strip().isdigit():
            val = int(recidx.strip())
            if val >= 1:
                return val - 1
        src = attrs_dict.get("src") or ""
        m_emb = _KINDLE_EMBED_RE.search(src)
        if m_emb:
            try:
                val = int(m_emb.group(1), 32)
                if val >= 1:
                    return val - 1
            except ValueError:
                pass
        return None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t == "title":
            self._in_html_title = True
            return
        if t in self._SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return

        attrs_dict = {k.lower(): (v or "") for k, v in attrs}

        if t == "mbp:pagebreak":
            self._new_section()
            return

        if t in self._HEADING_TAGS:
            self._close_block()
            self._heading_tag = t
            self._heading_buf = []
            return

        if t in ("p", "div"):
            self._close_block()
            return

        if t == "br":
            if self._heading_tag is not None:
                self._heading_buf.append(" ")
            elif self._cell_el is not None:
                _append_text_to_fb2_el(self._cell_el, " ")
            else:
                self._close_block()
            return

        if t == "hr":
            self._close_block()
            ET.SubElement(self._active_container(), _fb2_tag("empty-line"))
            return

        if t == "blockquote":
            self._close_block()
            if self._cite_el is None:
                self._cite_el = ET.SubElement(self.cur_sec, _fb2_tag("cite"))
            return

        if t in ("ul", "ol"):
            self._close_block()
            self._list_stack.append((t, 0))
            return

        if t == "li":
            self._close_block()
            p_el = self._ensure_block()
            if self._list_stack:
                ltype, cnt = self._list_stack[-1]
                cnt += 1
                self._list_stack[-1] = (ltype, cnt)
                p_el.text = f"{cnt}. " if ltype == "ol" else "• "
            else:
                p_el.text = "• "
            return

        if t == "table":
            self._close_block()
            self._table_el = ET.SubElement(self._active_container(), _fb2_tag("table"))
            self._tr_el = None
            self._cell_el = None
            return

        if t == "tr" and self._table_el is not None:
            self._tr_el = ET.SubElement(self._table_el, _fb2_tag("tr"))
            self._cell_el = None
            return

        if t in ("td", "th") and self._table_el is not None:
            if self._tr_el is None:
                self._tr_el = ET.SubElement(self._table_el, _fb2_tag("tr"))
            self._cell_el = ET.SubElement(self._tr_el, _fb2_tag("th" if t == "th" else "td"))
            return

        if t == "img":
            img_idx = self._resolve_img_index(attrs_dict)
            if img_idx is not None:
                bid = self.register_image_cb(img_idx)
                if bid:
                    if self._cur_block is None and self._cell_el is None:
                        ET.SubElement(
                            self._active_container(),
                            _fb2_tag("image"),
                            {f"{{{XLINK_NS}}}href": f"#{bid}"},
                        )
                    else:
                        target = self._inline_stack[-1] if self._inline_stack else self._ensure_block()
                        ET.SubElement(target, _fb2_tag("image"), {f"{{{XLINK_NS}}}href": f"#{bid}"})
            return

        if t in self._INLINE_MAP and self._heading_tag is None:
            fb2_inline = self._INLINE_MAP[t]
            parent = self._inline_stack[-1] if self._inline_stack else self._ensure_block()
            el = ET.SubElement(parent, _fb2_tag(fb2_inline))
            self._inline_stack.append(el)

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t == "title":
            self._in_html_title = False
            return
        if t in self._SKIP_TAGS:
            if self._skip_depth > 0:
                self._skip_depth -= 1
            return
        if self._skip_depth > 0:
            return

        if self._heading_tag == t:
            htxt = _clean_text("".join(self._heading_buf))
            self._heading_tag = None
            self._heading_buf = []
            if htxt:
                lvl = int(t[1])
                if lvl <= 3:
                    if len(self.cur_sec) > 0:
                        self.cur_sec = ET.SubElement(self.body_el, _fb2_tag("section"))
                    title_el = ET.SubElement(self.cur_sec, _fb2_tag("title"))
                    ET.SubElement(title_el, _fb2_tag("p")).text = htxt
                else:
                    ET.SubElement(self.cur_sec, _fb2_tag("subtitle")).text = htxt
            return

        if t in ("p", "div", "li"):
            self._close_block()
            return

        if t == "blockquote":
            self._close_block()
            if self._cite_el is not None:
                if len(self._cite_el) == 0 and self._cite_el in list(self.cur_sec):
                    self.cur_sec.remove(self._cite_el)
                self._cite_el = None
            return

        if t in ("ul", "ol"):
            self._close_block()
            if self._list_stack:
                self._list_stack.pop()
            return

        if t in ("td", "th"):
            self._cell_el = None
            return

        if t == "tr":
            if self._tr_el is not None and len(self._tr_el) == 0 and self._table_el is not None:
                self._table_el.remove(self._tr_el)
            self._tr_el = None
            self._cell_el = None
            return

        if t == "table":
            if self._table_el is not None and len(self._table_el) == 0:
                parent = self._active_container()
                if self._table_el in list(parent):
                    parent.remove(self._table_el)
            self._table_el = None
            self._tr_el = None
            self._cell_el = None
            return

        if t in self._INLINE_MAP and self._inline_stack:
            self._inline_stack.pop()

    def handle_data(self, data: str) -> None:
        if not data:
            return
        if self._in_html_title:
            self.html_title += data
            return
        if self._skip_depth > 0:
            return
        if self._heading_tag is not None:
            self._heading_buf.append(data)
            return

        cleaned = re.sub(r"[ \t\r\n]+", " ", data)
        if not cleaned or (cleaned == " " and self._cur_block is None and self._cell_el is None):
            return
        target = self._inline_stack[-1] if self._inline_stack else self._ensure_block()
        _append_text_to_fb2_el(target, cleaned)

    def finalize(self) -> None:
        self._close_block()
        if len(self.cur_sec) == 0 and len(self.body_el) > 1:
            self.body_el.remove(self.cur_sec)


def _decode_mobi_text_bytes(raw_text: bytes, hdr: dict) -> str:
    if not hdr["has_mobi"]:
        # Чистый PalmDOC (TEXt/REAd): пробуем UTF-8 -> CP1251 -> CP1252
        for enc in ("utf-8", "cp1251", "cp1252"):
            try:
                return _XML_INVALID_CHARS_RE.sub("", raw_text.decode(enc))
            except UnicodeDecodeError:
                continue
        return _XML_INVALID_CHARS_RE.sub("", raw_text.decode("utf-8", errors="replace"))

    enc = hdr["encoding"]
    if enc == "utf-8":
        return _XML_INVALID_CHARS_RE.sub("", raw_text.decode("utf-8", errors="replace"))
    try:
        return _XML_INVALID_CHARS_RE.sub("", raw_text.decode(enc, errors="replace"))
    except LookupError:
        return _XML_INVALID_CHARS_RE.sub("", raw_text.decode("utf-8", errors="replace"))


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
