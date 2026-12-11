"""Общие хелперы построения FB2-оболочки и безопасного чтения текста для импортёров документов."""

from __future__ import annotations

import base64
import os
import xml.etree.ElementTree as ET

from core.epub_importer import (
    _XML_INVALID_CHARS_RE,
    _fb2_tag,
    _normalize_lang,
    _split_person_name,
)
from core.fs_utils import decode_bytes_with_fallback, split_ebook_ext

_MAX_TEXT_FILE_BYTES = 50 * 1024 * 1024


class DocImportError(RuntimeError):
    """Ошибка разбора или сохранения DOCX / TXT / Markdown."""


def _infer_author_title_from_filename(filepath: str) -> tuple[list[tuple[str, str, str]], str]:
    stem = split_ebook_ext(os.path.basename(filepath))[0].strip()
    if " - " in stem:
        left, right = [p.strip() for p in stem.split(" - ", 1)]
        if left and right and len(left) <= 60:
            return [_split_person_name(left)], right
    return [("", "", "")], stem or "Untitled"


def _decode_text_bytes(raw: bytes) -> str:
    return decode_bytes_with_fallback(raw, detect_bomless_utf16=True)


def _read_text_file_limited(filepath: str) -> str:
    if not filepath or not os.path.isfile(filepath):
        raise DocImportError(f"File not found: {filepath}")
    size = os.path.getsize(filepath)
    if size > _MAX_TEXT_FILE_BYTES:
        raise DocImportError(f"File exceeds size limit ({_MAX_TEXT_FILE_BYTES} bytes): {filepath}")
    with open(filepath, "rb") as fh:
        raw = fh.read(_MAX_TEXT_FILE_BYTES + 1)
    if len(raw) > _MAX_TEXT_FILE_BYTES:
        raise DocImportError(f"File exceeds size limit ({_MAX_TEXT_FILE_BYTES} bytes): {filepath}")
    return _XML_INVALID_CHARS_RE.sub("", _decode_text_bytes(raw)).replace("\r\n", "\n").replace("\r", "\n")


def _build_fb2_shell(
    *,
    title: str,
    authors: list[tuple[str, str, str]] | None = None,
    genres: list[str] | None = None,
    lang: str = "ru",
    annotation: str = "",
    series: str = "",
    series_num: str = "",
    publisher: str = "",
    program_used: str = "FBC GUI Importer",
) -> tuple[ET.Element, ET.Element]:
    fb2 = ET.Element(_fb2_tag("FictionBook"))
    desc = ET.SubElement(fb2, _fb2_tag("description"))
    ti = ET.SubElement(desc, _fb2_tag("title-info"))

    for g in (genres or ["unrecognised"]):
        ET.SubElement(ti, _fb2_tag("genre")).text = g

    for first, mid, last in (authors or [("", "", "")]):
        au = ET.SubElement(ti, _fb2_tag("author"))
        if first:
            ET.SubElement(au, _fb2_tag("first-name")).text = first
        if mid:
            ET.SubElement(au, _fb2_tag("middle-name")).text = mid
        ET.SubElement(au, _fb2_tag("last-name")).text = last

    ET.SubElement(ti, _fb2_tag("book-title")).text = title or ""

    if annotation:
        ann_el = ET.SubElement(ti, _fb2_tag("annotation"))
        for line in annotation.splitlines():
            if line.strip():
                ET.SubElement(ann_el, _fb2_tag("p")).text = line.strip()

    ET.SubElement(ti, _fb2_tag("lang")).text = _normalize_lang(lang)

    if series:
        seq_attr = {"name": series}
        if series_num:
            seq_attr["number"] = str(series_num)
        ET.SubElement(ti, _fb2_tag("sequence"), seq_attr)

    doc_info = ET.SubElement(desc, _fb2_tag("document-info"))
    ET.SubElement(doc_info, _fb2_tag("program-used")).text = program_used

    if publisher:
        pub_info = ET.SubElement(desc, _fb2_tag("publish-info"))
        ET.SubElement(pub_info, _fb2_tag("publisher")).text = publisher

    body = ET.SubElement(fb2, _fb2_tag("body"))
    return fb2, body


def _append_notes_and_binaries(
    fb2: ET.Element,
    footnotes: dict[str, tuple[str, list[str]]],
    binaries: dict[str, tuple[str, bytes]],
) -> None:
    if footnotes:
        notes_body = ET.SubElement(fb2, _fb2_tag("body"), {"name": "notes"})
        for note_id, (note_title, paras) in footnotes.items():
            nsec = ET.SubElement(notes_body, _fb2_tag("section"), {"id": note_id})
            ntitle = ET.SubElement(nsec, _fb2_tag("title"))
            ET.SubElement(ntitle, _fb2_tag("p")).text = note_title
            for p_text in paras:
                ET.SubElement(nsec, _fb2_tag("p")).text = p_text

    for bin_id, (mime, raw_bytes) in binaries.items():
        bin_el = ET.SubElement(fb2, _fb2_tag("binary"), {"id": bin_id, "content-type": mime})
        bin_el.text = base64.b64encode(raw_bytes).decode("ascii")


def _append_text_to_fb2_el(parent: ET.Element, txt: str) -> None:
    if not txt:
        return
    cleaned = _XML_INVALID_CHARS_RE.sub("", txt)
    if not cleaned:
        return
    if len(parent) == 0:
        parent.text = (parent.text or "") + cleaned
    else:
        parent[-1].tail = (parent[-1].tail or "") + cleaned
