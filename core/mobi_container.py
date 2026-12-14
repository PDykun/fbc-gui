"""Низкоуровневый разбор контейнера PalmDB / PalmDOC / MOBI / EXTH и определение бейджа формата."""

from __future__ import annotations

import os
import re
import struct

from core.epub_importer import (
    _XML_INVALID_CHARS_RE,
    _clean_text,
    _strip_html_tags,
)
from core.fb2.common import normalize_isbn

_MAX_MOBI_FILE_BYTES = 150 * 1024 * 1024
_MAX_TEXT_DECOMPRESSED_BYTES = 64 * 1024 * 1024

_VALID_PDB_TYPES = frozenset({
    (b"BOOK", b"MOBI"),
    (b"TEXt", b"REAd"),
})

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


class MobiError(RuntimeError):
    """Общая ошибка разбора файла MOBI / PRC / AZW / AZW3."""


class MobiDrmError(MobiError):
    """Файл MOBI / PRC / AZW / AZW3 защищён DRM-шифрованием."""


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
    prev_start = table_end
    total_record_bytes = 0
    for i, start in enumerate(offsets):
        if start < prev_start or start > file_len:
            raise MobiError(f"Invalid or non-monotonic PalmDB record offset at index {i}: {start}")
        end = offsets[i + 1] if i + 1 < num_records else file_len
        if end < start or end > file_len:
            raise MobiError(f"Invalid PalmDB record range at index {i}: [{start}, {end}]")
        rec_len = end - start
        total_record_bytes += rec_len
        if total_record_bytes > _MAX_MOBI_FILE_BYTES:
            raise MobiError("PalmDB total record bytes exceed safety size limit")
        records.append(data[start:end])
        prev_start = end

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
