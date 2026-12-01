"""Встроенный импортёр DOCX, TXT и Markdown (.md) -> FB2 2.1 XML + обратная запись метаданных."""

from __future__ import annotations

import base64
import io
import os
import posixpath
import re
import stat
import tempfile
import xml.etree.ElementTree as ET
import zipfile

from core.epub_importer import (
    _IMAGE_MIMES,
    _MAX_SINGLE_ENTRY_BYTES,
    _MAX_TOTAL_UNCOMPRESSED_BYTES,
    _SAFE_ID_RE,
    _XML_INVALID_CHARS_RE,
    _build_zip_index,
    _clean_text,
    _convert_image_for_fb2,
    _fb2_tag,
    _join_person_name,
    _local_name,
    _normalize_lang,
    _read_zip_member,
    _safe_parse_xml,
    _split_person_name,
)
from core.fb2.common import FB2_NS, XLINK_NS, logger
from core.fb2_genres import normalize_genre_list
from core.fs_utils import atomic_replace
from core.zip_security import ZipReadBudget, ZipSecurityError, read_zip_entry_streaming

_MAX_TEXT_FILE_BYTES = 50 * 1024 * 1024
_MAX_MD_SINGLE_IMAGE_BYTES = 16 * 1024 * 1024
_MAX_MD_TOTAL_IMAGES_BYTES = 64 * 1024 * 1024

_DC_NS = "http://purl.org/dc/elements/1.1/"
_CP_NS = "http://schemas.openxmlformats.org/package/2006/metadata/core-properties"
_DCTERMS_NS = "http://purl.org/dc/terms/"
_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"

_TXT_HEADING_RE = re.compile(
    r"^(?:(?:глава|часть|книга|том|раздел|пролог|эпилог|введение|заключение|"
    r"chapter|part|book|prologue|epilogue|introduction)\b[^\n]{0,120}|"
    r"[IVXLCDM]{1,7}\.?(?:\s+[^\n]{1,100})?)$",
    re.IGNORECASE,
)
_MD_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_MD_HR_RE = re.compile(r"^\s*(?:[-*_]\s*){3,}$")
_MD_UL_RE = re.compile(r"^\s*[-*+]\s+(.+)$")
_MD_OL_RE = re.compile(r"^\s*(\d+)[.)]\s+(.+)$")
_MD_FOOTNOTE_DEF_RE = re.compile(r"^\[\^([^\]]+)\]:\s*(.+)$")
_MD_IMG_ONLY_RE = re.compile(r"^\s*!\[([^\]]*)\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)\s*$")
_MD_INLINE_TOKEN_RE = re.compile(
    r"(\*\*[^*]+?\*\*|__[^_]+?__|~~[^~]+?~~|`[^`]+?`|\*[^*\n]+?\*|_[^_\n]+?_|"
    r"\[\^[^\]]+\]|\[[^\]]+\]\([^)]+\))"
)


class DocImportError(RuntimeError):
    """Ошибка разбора или сохранения DOCX / TXT / Markdown."""


def _infer_author_title_from_filename(filepath: str) -> tuple[list[tuple[str, str, str]], str]:
    stem = os.path.splitext(os.path.basename(filepath))[0].strip()
    if " - " in stem:
        left, right = [p.strip() for p in stem.split(" - ", 1)]
        if left and right and len(left) <= 60:
            return [_split_person_name(left)], right
    return [("", "", "")], stem or "Untitled"


def _decode_text_bytes(raw: bytes) -> str:
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw[3:].decode("utf-8", errors="replace")
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16", errors="replace")
    for enc in ("utf-8", "windows-1251", "koi8-r", "latin1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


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
    ET.register_namespace("", FB2_NS)
    ET.register_namespace("l", XLINK_NS)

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


# ---------------------------------------------------------------------------
# DOCX -> FB2 2.1 XML + обратная запись метаданных в docProps/core.xml
# ---------------------------------------------------------------------------

def _w_attr(el: ET.Element, name: str, default: str = "") -> str:
    val = el.attrib.get(f"{{{_W_NS}}}{name}")
    if val is not None:
        return val
    return el.attrib.get(name, default)


def _parse_docx_styles_heading_levels(
    zf: zipfile.ZipFile,
    index: dict[str, zipfile.ZipInfo],
    *,
    budget: ZipReadBudget | None = None,
) -> dict[str, int]:
    """Строит карту styleId -> уровень заголовка (1..6, 0 для Title)."""
    levels: dict[str, int] = {}
    raw = _read_zip_member(zf, index, "word/styles.xml", budget=budget)
    if not raw:
        return levels
    try:
        root = _safe_parse_xml(raw)
    except Exception:
        return levels
    for st_el in root.iter():
        if _local_name(st_el.tag) != "style":
            continue
        sid = _w_attr(st_el, "styleId").strip()
        if not sid:
            continue
        name_val = ""
        for ch in st_el:
            if _local_name(ch.tag) == "name":
                name_val = _w_attr(ch, "val").strip().lower()
                break
        m = re.match(r"^(?:heading|заголовок)\s*([1-6])$", name_val)
        if m:
            levels[sid] = int(m.group(1))
        elif name_val in ("title", "название"):
            levels[sid] = 0
    return levels


def _parse_docx_rels(
    zf: zipfile.ZipFile,
    index: dict[str, zipfile.ZipInfo],
    rels_path: str,
    *,
    budget: ZipReadBudget | None = None,
) -> dict[str, str]:
    rels: dict[str, str] = {}
    raw = _read_zip_member(zf, index, rels_path, budget=budget)
    if not raw:
        return rels
    try:
        root = _safe_parse_xml(raw)
    except Exception:
        return rels
    for rel in root.iter():
        if _local_name(rel.tag) != "relationship":
            continue
        rid = rel.attrib.get("Id", "").strip()
        target = rel.attrib.get("Target", "").strip().replace("\\", "/")
        if not rid or not target or target.startswith(("http://", "https://")):
            continue
        norm = posixpath.normpath(posixpath.join("word", target)).lstrip("/")
        if not norm.startswith("../"):
            rels[rid] = norm
    return rels


def _parse_docx_notes(
    zf: zipfile.ZipFile,
    index: dict[str, zipfile.ZipInfo],
    member_path: str,
    prefix: str,
    *,
    budget: ZipReadBudget | None = None,
) -> dict[str, list[str]]:
    notes: dict[str, list[str]] = {}
    raw = _read_zip_member(zf, index, member_path, budget=budget)
    if not raw:
        return notes
    try:
        root = _safe_parse_xml(raw)
    except Exception:
        return notes
    for note_el in root:
        if _local_name(note_el.tag) not in ("footnote", "endnote"):
            continue
        nid = _w_attr(note_el, "id").strip()
        ntype = _w_attr(note_el, "type").strip().lower()
        if not nid or ntype in ("separator", "continuationseparator", "continuationnotice"):
            continue
        paras = []
        for p_el in note_el:
            if _local_name(p_el.tag) == "p":
                txt = _clean_text("".join(t.text or "" for t in p_el.iter() if _local_name(t.tag) == "t"))
                if txt:
                    paras.append(txt)
        if paras:
            notes[f"{prefix}_{nid}"] = paras
    return notes


def _parse_docx_core_meta(
    zf: zipfile.ZipFile,
    index: dict[str, zipfile.ZipInfo],
    *,
    budget: ZipReadBudget | None = None,
) -> dict:
    info = {"title": "", "authors": [], "annotation": "", "genres": [], "lang": "ru", "publisher": ""}
    core_raw = _read_zip_member(zf, index, "docProps/core.xml", budget=budget)
    if core_raw:
        try:
            root = _safe_parse_xml(core_raw)
            raw_subjects = []
            for ch in root:
                ln = _local_name(ch.tag)
                val = _clean_text("".join(ch.itertext()))
                if not val:
                    continue
                if ln == "title":
                    info["title"] = val
                elif ln == "creator":
                    info["authors"] = [_split_person_name(p) for p in re.split(r"[;,]", val) if p.strip()]
                elif ln == "description":
                    info["annotation"] = val
                elif ln in ("subject", "keywords"):
                    raw_subjects.extend(p.strip() for p in re.split(r"[;,]", val) if p.strip())
                elif ln == "language":
                    info["lang"] = _normalize_lang(val)
            info["genres"] = normalize_genre_list(raw_subjects)
        except Exception as e:
            logger.debug("Не удалось разобрать docProps/core.xml: %s", e)

    app_raw = _read_zip_member(zf, index, "docProps/app.xml", budget=budget)
    if app_raw:
        try:
            aroot = _safe_parse_xml(app_raw)
            for ch in aroot:
                if _local_name(ch.tag) == "company":
                    comp = _clean_text("".join(ch.itertext()))
                    if comp:
                        info["publisher"] = comp
                    break
        except Exception:
            pass
    return info


def _docx_paragraph_style_level(p_el: ET.Element, style_levels: dict[str, int]) -> tuple[int | None, bool]:
    """Возвращает (heading_level_or_None, is_list_item)."""
    level = None
    is_list = False
    for ch in p_el:
        if _local_name(ch.tag) != "ppr":
            continue
        for sub in ch:
            sln = _local_name(sub.tag)
            if sln == "pstyle":
                sid = _w_attr(sub, "val").strip()
                if sid in style_levels:
                    level = style_levels[sid]
                else:
                    m = re.match(r"^(?:heading|заголовок)\s*([1-6])$", sid, re.IGNORECASE)
                    if m:
                        level = int(m.group(1))
                    elif sid.lower() in ("title", "название"):
                        level = 0
            elif sln == "numpr":
                is_list = True
        break
    return level, is_list


def _docx_is_run_flag_on(rpr: ET.Element, tag_name: str) -> bool:
    for ch in rpr:
        if _local_name(ch.tag) == tag_name:
            val = _w_attr(ch, "val", "1").strip().lower()
            return val not in ("0", "false", "none")
    return False


def _docx_run_vert_align(rpr: ET.Element) -> str:
    for ch in rpr:
        if _local_name(ch.tag) == "vertalign":
            return _w_attr(ch, "val").strip().lower()
    return ""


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


def docx_to_fb2_bytes(filepath: str) -> bytes:
    """Конвертирует файл .docx в байты FB2 2.1 XML без внешних зависимостей."""
    if not filepath or not os.path.isfile(filepath):
        raise DocImportError(f"DOCX file not found: {filepath}")
    try:
        with zipfile.ZipFile(filepath, "r") as zf:
            budget = ZipReadBudget(
                max_total_bytes=_MAX_TOTAL_UNCOMPRESSED_BYTES,
                max_entry_bytes=_MAX_SINGLE_ENTRY_BYTES,
            )
            index = _build_zip_index(zf)
            doc_raw = _read_zip_member(zf, index, "word/document.xml", budget=budget)
            if not doc_raw:
                raise DocImportError("word/document.xml not found in DOCX")
            doc_root = _safe_parse_xml(doc_raw)
            style_levels = _parse_docx_styles_heading_levels(zf, index, budget=budget)
            rels = _parse_docx_rels(zf, index, "word/_rels/document.xml.rels", budget=budget)
            raw_notes: dict[str, list[str]] = {}
            raw_notes.update(_parse_docx_notes(zf, index, "word/footnotes.xml", "fn", budget=budget))
            raw_notes.update(_parse_docx_notes(zf, index, "word/endnotes.xml", "en", budget=budget))
            core = _parse_docx_core_meta(zf, index, budget=budget)

            fallback_authors, fallback_title = _infer_author_title_from_filename(filepath)
            title = core["title"] or fallback_title
            authors = core["authors"] or fallback_authors

            fb2, body = _build_fb2_shell(
                title=title,
                authors=authors,
                genres=core["genres"],
                lang=core["lang"],
                annotation=core["annotation"],
                publisher=core["publisher"],
                program_used="FBC GUI DOCX Importer",
            )

            binaries: dict[str, tuple[str, bytes]] = {}
            path_to_bin: dict[str, str] = {}
            used_notes: dict[str, tuple[str, list[str]]] = {}
            note_counter = 0

            def _reg_media(zip_path: str) -> str:
                if zip_path in path_to_bin:
                    return path_to_bin[zip_path]
                raw_img = _read_zip_member(zf, index, zip_path, budget=budget)
                if not raw_img:
                    return ""
                ext = posixpath.splitext(zip_path)[1].lower()
                mime = _IMAGE_MIMES.get(ext, "")
                if mime == "image/svg+xml":
                    return ""
                conv_bytes, conv_mime = _convert_image_for_fb2(raw_img, mime)
                base = _SAFE_ID_RE.sub("_", posixpath.basename(zip_path))
                if not base or not base[0].isalpha():
                    base = f"img_{len(binaries) + 1}_{base}"
                bid = base
                while bid in binaries:
                    bid = f"img_{len(binaries) + 1}_{base}"
                binaries[bid] = (conv_mime, conv_bytes)
                path_to_bin[zip_path] = bid
                return bid

            def _fill_paragraph_runs(target_p: ET.Element, p_el: ET.Element) -> None:
                nonlocal note_counter
                for child in p_el:
                    cln = _local_name(child.tag)
                    if cln == "hyperlink":
                        _fill_paragraph_runs(target_p, child)
                        continue
                    if cln != "r":
                        continue
                    rpr = next((sub for sub in child if _local_name(sub.tag) == "rpr"), None)
                    is_bold = _docx_is_run_flag_on(rpr, "b") if rpr is not None else False
                    is_italic = _docx_is_run_flag_on(rpr, "i") if rpr is not None else False
                    is_strike = _docx_is_run_flag_on(rpr, "strike") if rpr is not None else False
                    valign = _docx_run_vert_align(rpr) if rpr is not None else ""

                    for sub in child:
                        sln = _local_name(sub.tag)
                        if sln in ("t", "tab", "br", "cr"):
                            txt = "\t" if sln == "tab" else (" " if sln in ("br", "cr") else (sub.text or ""))
                            if not txt:
                                continue
                            holder = target_p
                            if is_bold:
                                holder = ET.SubElement(holder, _fb2_tag("strong"))
                            if is_italic:
                                holder = ET.SubElement(holder, _fb2_tag("emphasis"))
                            if is_strike:
                                holder = ET.SubElement(holder, _fb2_tag("strikethrough"))
                            if valign == "superscript":
                                holder = ET.SubElement(holder, _fb2_tag("sup"))
                            elif valign == "subscript":
                                holder = ET.SubElement(holder, _fb2_tag("sub"))
                            _append_text_to_fb2_el(holder, txt)
                        elif sln in ("footnotereference", "endnotereference"):
                            nid = _w_attr(sub, "id").strip()
                            key = f"{'fn' if sln == 'footnotereference' else 'en'}_{nid}"
                            if key in raw_notes:
                                if key not in used_notes:
                                    note_counter += 1
                                    used_notes[key] = (str(note_counter), raw_notes[key])
                                label_num = used_notes[key][0]
                                a_el = ET.SubElement(
                                    target_p,
                                    _fb2_tag("a"),
                                    {f"{{{XLINK_NS}}}href": f"#{key}", "type": "note"},
                                )
                                a_el.text = f"[{label_num}]"
                        elif sln == "drawing":
                            for blip in sub.iter():
                                if _local_name(blip.tag) == "blip":
                                    rid = blip.attrib.get(f"{{{_R_NS}}}embed") or blip.attrib.get("embed") or ""
                                    if rid in rels:
                                        bid = _reg_media(rels[rid])
                                        if bid:
                                            ET.SubElement(target_p, _fb2_tag("image"), {f"{{{XLINK_NS}}}href": f"#{bid}"})

            wbody = next((e for e in doc_root.iter() if _local_name(e.tag) == "body"), doc_root)
            cur_sec = ET.SubElement(body, _fb2_tag("section"))

            for child in wbody:
                ln = _local_name(child.tag)
                if ln == "p":
                    h_lvl, is_list = _docx_paragraph_style_level(child, style_levels)
                    plain_txt = _clean_text("".join(t.text or "" for t in child.iter() if _local_name(t.tag) == "t"))
                    if h_lvl is not None and plain_txt:
                        if h_lvl in (0, 1, 2):
                            if len(cur_sec) > 0:
                                cur_sec = ET.SubElement(body, _fb2_tag("section"))
                            t_el = ET.SubElement(cur_sec, _fb2_tag("title"))
                            ET.SubElement(t_el, _fb2_tag("p")).text = plain_txt
                        else:
                            ET.SubElement(cur_sec, _fb2_tag("subtitle")).text = plain_txt
                        continue
                    p_el = ET.SubElement(cur_sec, _fb2_tag("p"))
                    if is_list:
                        p_el.text = "• "
                    _fill_paragraph_runs(p_el, child)
                    has_img = any(_local_name(k.tag) == "image" for k in p_el.iter())
                    if not _clean_text("".join(p_el.itertext())).lstrip("• ") and not has_img:
                        cur_sec.remove(p_el)
                elif ln == "tbl":
                    tbl = ET.SubElement(cur_sec, _fb2_tag("table"))
                    for tr in child:
                        if _local_name(tr.tag) != "tr":
                            continue
                        fb_tr = ET.SubElement(tbl, _fb2_tag("tr"))
                        for tc in tr:
                            if _local_name(tc.tag) != "tc":
                                continue
                            fb_td = ET.SubElement(fb_tr, _fb2_tag("td"))
                            cell_texts = [
                                _clean_text("".join(t.text or "" for t in p.iter() if _local_name(t.tag) == "t"))
                                for p in tc
                                if _local_name(p.tag) == "p"
                            ]
                            fb_td.text = " ".join(c for c in cell_texts if c)
                        if len(fb_tr) == 0:
                            tbl.remove(fb_tr)
                    if len(tbl) == 0:
                        cur_sec.remove(tbl)

            if len(cur_sec) == 0 and len(body) > 1:
                body.remove(cur_sec)
            if len(body) == 0 or (len(body) == 1 and len(body[0]) == 0):
                if len(body) == 0:
                    cur_sec = ET.SubElement(body, _fb2_tag("section"))
                ET.SubElement(body[0], _fb2_tag("p")).text = title

            _append_notes_and_binaries(fb2, used_notes, binaries)
            return ET.tostring(fb2, encoding="utf-8", xml_declaration=True)
    except DocImportError:
        raise
    except zipfile.BadZipFile as e:
        raise DocImportError(f"Invalid DOCX archive: {e}") from e
    except Exception as e:
        raise DocImportError(f"Failed to parse DOCX: {e}") from e


def save_docx_metadata_to_source(docx_path: str, meta: dict) -> str:
    """Атомарно обновляет метаданные docProps/core.xml внутри .docx."""
    if not docx_path or not os.path.isfile(docx_path):
        raise FileNotFoundError(f"DOCX file not found: {docx_path}")

    orig_mode = None
    if os.name != "nt":
        try:
            orig_mode = stat.S_IMODE(os.stat(docx_path).st_mode)
        except OSError:
            orig_mode = 0o644

    parent_dir = os.path.dirname(os.path.abspath(docx_path)) or "."
    fd, tmp_docx = tempfile.mkstemp(prefix=".fbc_save_", suffix=".docx", dir=parent_dir)
    os.close(fd)

    try:
        ET.register_namespace("cp", _CP_NS)
        ET.register_namespace("dc", _DC_NS)
        ET.register_namespace("dcterms", _DCTERMS_NS)

        with zipfile.ZipFile(docx_path, "r") as zin:
            budget = ZipReadBudget(
                max_total_bytes=_MAX_TOTAL_UNCOMPRESSED_BYTES,
                max_entry_bytes=_MAX_SINGLE_ENTRY_BYTES,
            )
            index = _build_zip_index(zin)
            core_raw = _read_zip_member(zin, index, "docProps/core.xml", budget=budget)
            if core_raw:
                core_root = _safe_parse_xml(core_raw)
            else:
                core_root = ET.Element(f"{{{_CP_NS}}}coreProperties")

            def _set_dc(tag_local: str, value: str) -> None:
                el = next((c for c in core_root if _local_name(c.tag) == tag_local), None)
                clean_v = (value or "").strip()
                if clean_v:
                    if el is None:
                        el = ET.SubElement(core_root, f"{{{_DC_NS}}}{tag_local}")
                    el.text = clean_v
                elif el is not None:
                    core_root.remove(el)

            _set_dc("title", meta.get("title", ""))
            _set_dc("creator", _join_person_name(meta.get("first", ""), meta.get("mid", ""), meta.get("last", "")))
            if "annotation" in meta:
                _set_dc("description", meta.get("annotation", ""))
            if "genres" in meta:
                genres_list = normalize_genre_list(meta.get("genres"))
                _set_dc("subject", ", ".join(genres_list))
            if "lang" in meta:
                _set_dc("language", meta.get("lang", ""))

            new_core_bytes = ET.tostring(core_root, encoding="utf-8", xml_declaration=True)
            wrote_core = False
            with zipfile.ZipFile(tmp_docx, "w") as zout:
                for info in zin.infolist():
                    norm = info.filename.replace("\\", "/").lstrip("/")
                    if norm.lower() == "docprops/core.xml":
                        zout.writestr(info.filename, new_core_bytes, compress_type=zipfile.ZIP_DEFLATED)
                        wrote_core = True
                    else:
                        try:
                            raw_entry = read_zip_entry_streaming(
                                zin, info, max_bytes=_MAX_SINGLE_ENTRY_BYTES, budget=budget
                            )
                        except ZipSecurityError as exc:
                            raise DocImportError(str(exc)) from exc
                        zout.writestr(info, raw_entry)
                if not wrote_core:
                    zout.writestr("docProps/core.xml", new_core_bytes, compress_type=zipfile.ZIP_DEFLATED)

        with zipfile.ZipFile(tmp_docx, "r") as zchk:
            bad = zchk.testzip()
            if bad is not None:
                raise DocImportError(f"DOCX integrity check failed ({bad})")

        if orig_mode is not None:
            try:
                os.chmod(tmp_docx, orig_mode)
            except OSError:
                pass
        atomic_replace(tmp_docx, docx_path)
        logger.info("Метаданные сохранены в исходный DOCX: %s", docx_path)
        return docx_path
    except Exception:
        if os.path.exists(tmp_docx):
            os.remove(tmp_docx)
        raise


# ---------------------------------------------------------------------------
# TXT и Markdown (.md) -> FB2 2.1 XML + YAML frontmatter write-back для .md
# ---------------------------------------------------------------------------

def _create_frontmatter_yaml():
    from ruamel.yaml import YAML

    yaml = YAML(typ="rt")
    yaml.preserve_quotes = True
    yaml.allow_unicode = True
    yaml.default_flow_style = False
    yaml.width = 4096
    return yaml


def _split_yaml_frontmatter_raw(text: str) -> tuple[str | None, str]:
    """Отделяет сырой YAML frontmatter (между ---) от тела Markdown."""
    if not text.startswith("---\n"):
        return None, text
    end_idx = text.find("\n---\n", 4)
    if end_idx == -1:
        if text.endswith("\n---"):
            return text[4:len(text) - 4], ""
        return None, text
    return text[4:end_idx], text[end_idx + 5:]


def _load_yaml_frontmatter_mapping(raw_fm: str | None):
    """Загружает YAML frontmatter в CommentedMap с сохранением кастомных ключей, типов и комментариев."""
    from ruamel.yaml.comments import CommentedMap

    if not raw_fm:
        return CommentedMap()
    try:
        yaml = _create_frontmatter_yaml()
        loaded = yaml.load(io.StringIO(raw_fm))
        if isinstance(loaded, CommentedMap):
            return loaded
        if isinstance(loaded, dict):
            cmap = CommentedMap()
            for k, v in loaded.items():
                cmap[k] = v
            return cmap
    except Exception as e:
        logger.debug("Не удалось разобрать YAML frontmatter через ruamel.yaml, используется fallback: %s", e)
    fallback = CommentedMap()
    for line in raw_fm.splitlines():
        if ":" not in line or line.lstrip().startswith("#"):
            continue
        k, v = line.split(":", 1)
        key = k.strip()
        val = v.strip().strip('"').strip("'").strip()
        if key and val:
            fallback[key] = val
    return fallback


def _parse_yaml_frontmatter(text: str) -> tuple[dict[str, str], str]:
    """Разбирает YAML frontmatter в начале Markdown-файла в плоский словарь строк."""
    raw_fm, body = _split_yaml_frontmatter_raw(text)
    if raw_fm is None:
        return {}, text
    fm_map = _load_yaml_frontmatter_mapping(raw_fm)
    meta: dict[str, str] = {}
    for raw_k, raw_v in fm_map.items():
        key = str(raw_k).strip().lower()
        if not key or raw_v is None:
            continue
        if isinstance(raw_v, (list, tuple)):
            val = ", ".join(str(x).strip() for x in raw_v if str(x).strip())
        else:
            val = str(raw_v).strip()
        if val:
            meta[key] = val
    return meta, body


def _append_md_inline(
    target: ET.Element,
    text: str,
    note_map: dict[str, str],
) -> None:
    pos = 0
    for m in _MD_INLINE_TOKEN_RE.finditer(text):
        if m.start() > pos:
            _append_text_to_fb2_el(target, text[pos:m.start()])
        tok = m.group(0)
        if (tok.startswith("**") and tok.endswith("**")) or (tok.startswith("__") and tok.endswith("__")):
            ET.SubElement(target, _fb2_tag("strong")).text = tok[2:-2]
        elif tok.startswith("~~") and tok.endswith("~~"):
            ET.SubElement(target, _fb2_tag("strikethrough")).text = tok[2:-2]
        elif tok.startswith("`") and tok.endswith("`"):
            ET.SubElement(target, _fb2_tag("code")).text = tok[1:-1]
        elif (tok.startswith("*") and tok.endswith("*")) or (tok.startswith("_") and tok.endswith("_")):
            ET.SubElement(target, _fb2_tag("emphasis")).text = tok[1:-1]
        elif tok.startswith("[^") and tok.endswith("]"):
            nid = tok[2:-1].strip()
            if nid in note_map:
                a_el = ET.SubElement(
                    target,
                    _fb2_tag("a"),
                    {f"{{{XLINK_NS}}}href": f"#{note_map[nid]}", "type": "note"},
                )
                a_el.text = f"[{nid}]"
            else:
                _append_text_to_fb2_el(target, tok)
        elif tok.startswith("[") and "](" in tok and tok.endswith(")"):
            label = tok[1:tok.index("](")]
            _append_text_to_fb2_el(target, label)
        pos = m.end()
    if pos < len(text):
        _append_text_to_fb2_el(target, text[pos:])


def md_to_fb2_bytes(filepath: str) -> bytes:
    """Конвертирует Markdown (.md) в FB2 2.1 XML (YAML frontmatter, заголовки, списки, таблицы, сноски, картинки)."""
    raw_text = _read_text_file_limited(filepath)
    fm, body_text = _parse_yaml_frontmatter(raw_text)

    fallback_authors, fallback_title = _infer_author_title_from_filename(filepath)
    title = fm.get("title") or fallback_title
    authors = [_split_person_name(fm["author"])] if fm.get("author") else fallback_authors
    genres = normalize_genre_list([g.strip() for g in re.split(r"[;,]", fm.get("genres") or fm.get("tags") or "") if g.strip()])
    lang = fm.get("lang") or fm.get("language") or "ru"
    annotation = fm.get("description") or fm.get("annotation") or ""
    series = fm.get("series") or ""
    series_num = fm.get("series_index") or fm.get("num") or ""

    # Предварительно собираем определения сносок [^id]: ...
    lines = body_text.splitlines()
    raw_footnotes: dict[str, list[str]] = {}
    clean_lines: list[str] = []
    for ln in lines:
        m_fn = _MD_FOOTNOTE_DEF_RE.match(ln)
        if m_fn:
            raw_footnotes.setdefault(m_fn.group(1).strip(), []).append(m_fn.group(2).strip())
        else:
            clean_lines.append(ln)

    note_map: dict[str, str] = {}
    footnotes: dict[str, tuple[str, list[str]]] = {}
    for idx, (orig_id, paras) in enumerate(raw_footnotes.items(), start=1):
        fb2_id = f"md_note_{idx}"
        note_map[orig_id] = fb2_id
        footnotes[fb2_id] = (orig_id, paras)

    fb2, body = _build_fb2_shell(
        title=title,
        authors=authors,
        genres=genres,
        lang=lang,
        annotation=annotation,
        series=series,
        series_num=series_num,
        program_used="FBC GUI Markdown Importer",
    )

    base_dir = os.path.dirname(os.path.abspath(filepath))
    binaries: dict[str, tuple[str, bytes]] = {}
    total_img_bytes = 0

    def _register_local_img(href: str) -> str:
        nonlocal total_img_bytes
        clean_href = href.strip()
        if not clean_href or clean_href.startswith(("http://", "https://", "data:")):
            return ""
        cand = os.path.realpath(os.path.join(base_dir, clean_href))
        real_base = os.path.realpath(base_dir)
        try:
            if os.path.commonpath([cand, real_base]) != real_base:
                return ""
        except ValueError:
            return ""
        if not os.path.isfile(cand):
            return ""
        file_size = os.path.getsize(cand)
        if file_size > _MAX_MD_SINGLE_IMAGE_BYTES:
            return ""
        if total_img_bytes + file_size > _MAX_MD_TOTAL_IMAGES_BYTES:
            logger.warning(
                "Пропущено изображение '%s': превышен совокупный лимит встроенных изображений (%d байт)",
                clean_href,
                _MAX_MD_TOTAL_IMAGES_BYTES,
            )
            return ""
        ext = os.path.splitext(cand)[1].lower()
        mime = _IMAGE_MIMES.get(ext, "")
        if not mime or mime == "image/svg+xml":
            return ""
        with open(cand, "rb") as fh:
            raw_img = fh.read(_MAX_MD_SINGLE_IMAGE_BYTES + 1)
        if len(raw_img) > _MAX_MD_SINGLE_IMAGE_BYTES:
            return ""
        conv_bytes, conv_mime = _convert_image_for_fb2(raw_img, mime)
        if total_img_bytes + len(conv_bytes) > _MAX_MD_TOTAL_IMAGES_BYTES:
            logger.warning(
                "Пропущено изображение '%s': превышен совокупный лимит встроенных изображений (%d байт)",
                clean_href,
                _MAX_MD_TOTAL_IMAGES_BYTES,
            )
            return ""
        total_img_bytes += len(conv_bytes)
        bid = _SAFE_ID_RE.sub("_", os.path.basename(cand))
        if not bid or not bid[0].isalpha():
            bid = f"img_{len(binaries) + 1}_{bid}"
        while bid in binaries:
            bid = f"img_{len(binaries) + 1}_{bid}"
        binaries[bid] = (conv_mime, conv_bytes)
        return bid

    cur_sec = ET.SubElement(body, _fb2_tag("section"))
    i = 0
    n = len(clean_lines)
    in_code = False
    para_buf: list[str] = []

    def _flush_para() -> None:
        if not para_buf:
            return
        joined = " ".join(s.strip() for s in para_buf if s.strip())
        para_buf.clear()
        if joined:
            p_el = ET.SubElement(cur_sec, _fb2_tag("p"))
            _append_md_inline(p_el, joined, note_map)

    while i < n:
        ln = clean_lines[i]
        stripped = ln.strip()

        if stripped.startswith("```"):
            _flush_para()
            in_code = not in_code
            i += 1
            continue
        if in_code:
            if ln.rstrip():
                p_el = ET.SubElement(cur_sec, _fb2_tag("p"))
                ET.SubElement(p_el, _fb2_tag("code")).text = ln.rstrip()
            i += 1
            continue

        if not stripped:
            _flush_para()
            i += 1
            continue

        m_h = _MD_HEADING_RE.match(stripped)
        if m_h:
            _flush_para()
            lvl = len(m_h.group(1))
            htxt = _clean_text(m_h.group(2))
            if lvl <= 2:
                if len(cur_sec) > 0:
                    cur_sec = ET.SubElement(body, _fb2_tag("section"))
                t_el = ET.SubElement(cur_sec, _fb2_tag("title"))
                ET.SubElement(t_el, _fb2_tag("p")).text = htxt
            else:
                ET.SubElement(cur_sec, _fb2_tag("subtitle")).text = htxt
            i += 1
            continue

        if _MD_HR_RE.match(stripped):
            _flush_para()
            ET.SubElement(cur_sec, _fb2_tag("empty-line"))
            i += 1
            continue

        m_img = _MD_IMG_ONLY_RE.match(stripped)
        if m_img:
            _flush_para()
            bid = _register_local_img(m_img.group(2))
            if bid:
                ET.SubElement(cur_sec, _fb2_tag("image"), {f"{{{XLINK_NS}}}href": f"#{bid}"})
            i += 1
            continue

        if stripped.startswith(">"):
            _flush_para()
            cite_el = ET.SubElement(cur_sec, _fb2_tag("cite"))
            while i < n and clean_lines[i].strip().startswith(">"):
                qtxt = clean_lines[i].strip().lstrip(">").strip()
                if qtxt:
                    p_el = ET.SubElement(cite_el, _fb2_tag("p"))
                    _append_md_inline(p_el, qtxt, note_map)
                i += 1
            if len(cite_el) == 0:
                cur_sec.remove(cite_el)
            continue

        if stripped.startswith("|") and stripped.endswith("|") and i + 1 < n and "---" in clean_lines[i + 1]:
            _flush_para()
            tbl = ET.SubElement(cur_sec, _fb2_tag("table"))
            row_idx = 0
            while i < n and clean_lines[i].strip().startswith("|"):
                cells = [c.strip() for c in clean_lines[i].strip().strip("|").split("|")]
                if row_idx == 1 and all(set(c) <= set("-: ") for c in cells if c):
                    row_idx += 1
                    i += 1
                    continue
                tr = ET.SubElement(tbl, _fb2_tag("tr"))
                tag = "th" if row_idx == 0 else "td"
                for c in cells:
                    cell_el = ET.SubElement(tr, _fb2_tag(tag))
                    _append_md_inline(cell_el, c, note_map)
                row_idx += 1
                i += 1
            continue

        m_ul = _MD_UL_RE.match(ln)
        if m_ul:
            _flush_para()
            p_el = ET.SubElement(cur_sec, _fb2_tag("p"))
            p_el.text = "• "
            _append_md_inline(p_el, m_ul.group(1).strip(), note_map)
            i += 1
            continue

        m_ol = _MD_OL_RE.match(ln)
        if m_ol:
            _flush_para()
            p_el = ET.SubElement(cur_sec, _fb2_tag("p"))
            p_el.text = f"{m_ol.group(1)}. "
            _append_md_inline(p_el, m_ol.group(2).strip(), note_map)
            i += 1
            continue

        para_buf.append(stripped)
        i += 1

    _flush_para()
    if len(cur_sec) == 0 and len(body) > 1:
        body.remove(cur_sec)
    if len(body) == 0 or (len(body) == 1 and len(body[0]) == 0):
        if len(body) == 0:
            ET.SubElement(body, _fb2_tag("section"))
        ET.SubElement(body[0], _fb2_tag("p")).text = title

    _append_notes_and_binaries(fb2, footnotes, binaries)
    return ET.tostring(fb2, encoding="utf-8", xml_declaration=True)


def save_md_metadata_to_source(md_path: str, meta: dict) -> str:
    """Атомарно сохраняет метаданные в YAML frontmatter в начале .md файла, сохраняя неизвестные ключи."""
    if not md_path or not os.path.isfile(md_path):
        raise FileNotFoundError(f"Markdown file not found: {md_path}")
    raw_text = _read_text_file_limited(md_path)
    raw_fm, body = _split_yaml_frontmatter_raw(raw_text)
    fm_map = _load_yaml_frontmatter_mapping(raw_fm)

    def _find_key(*candidates: str) -> str:
        low_to_orig = {str(k).strip().lower(): k for k in fm_map}
        for cand in candidates:
            if cand in low_to_orig:
                return low_to_orig[cand]
        return candidates[0]

    def _set_or_pop(candidates: tuple[str, ...], value: str) -> None:
        target_key = _find_key(*candidates)
        clean_val = str(value or "").replace("\r\n", "\n").replace("\r", "\n").strip()
        if clean_val:
            fm_map[target_key] = clean_val
        else:
            for cand in candidates:
                for existing in list(fm_map.keys()):
                    if str(existing).strip().lower() == cand:
                        fm_map.pop(existing, None)

    _set_or_pop(("title",), meta.get("title") or "")
    author_str = _join_person_name(meta.get("first", ""), meta.get("mid", ""), meta.get("last", ""))
    _set_or_pop(("author",), author_str)
    _set_or_pop(("series",), meta.get("series") or "")
    _set_or_pop(("series_index", "num"), meta.get("num") or "")
    _set_or_pop(("lang", "language"), meta.get("lang") or "")
    genres = normalize_genre_list(meta.get("genres"))
    _set_or_pop(("genres",), ", ".join(genres) if genres else "")
    _set_or_pop(("description", "annotation"), meta.get("annotation") or "")

    yaml = _create_frontmatter_yaml()
    buf = io.StringIO()
    if len(fm_map) > 0:
        yaml.dump(fm_map, buf)
        dumped = buf.getvalue().rstrip("\n")
        new_content = f"---\n{dumped}\n---\n\n{body.lstrip(chr(10))}"
    else:
        new_content = body.lstrip("\n")

    orig_mode = None
    if os.name != "nt":
        try:
            orig_mode = stat.S_IMODE(os.stat(md_path).st_mode)
        except OSError:
            orig_mode = 0o644

    parent_dir = os.path.dirname(os.path.abspath(md_path)) or "."
    fd, tmp_md = tempfile.mkstemp(prefix=".fbc_save_", suffix=".md", dir=parent_dir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(new_content)
            fh.flush()
            os.fsync(fh.fileno())
        if orig_mode is not None:
            try:
                os.chmod(tmp_md, orig_mode)
            except OSError:
                pass
        atomic_replace(tmp_md, md_path)
        logger.info("Метаданные сохранены в YAML frontmatter Markdown: %s", md_path)
        return md_path
    except Exception:
        if os.path.exists(tmp_md):
            os.remove(tmp_md)
        raise


def txt_to_fb2_bytes(filepath: str) -> bytes:
    """Конвертирует обычный текстовый файл (.txt) в FB2 2.1 XML с авторазбивкой на главы."""
    raw_text = _read_text_file_limited(filepath)
    authors, title = _infer_author_title_from_filename(filepath)

    fb2, body = _build_fb2_shell(
        title=title,
        authors=authors,
        program_used="FBC GUI TXT Importer",
    )

    # Разбиваем на абзацы: если есть двойные переводы строк — по ним, иначе каждая непустая строка = абзац
    blocks = [b.strip() for b in re.split(r"\n\s*\n+", raw_text) if b.strip()]
    if len(blocks) == 1 and "\n" in blocks[0]:
        blocks = [ln.strip() for ln in blocks[0].splitlines() if ln.strip()]

    cur_sec = ET.SubElement(body, _fb2_tag("section"))
    for blk in blocks:
        single_line = " ".join(ln.strip() for ln in blk.splitlines() if ln.strip())
        if not single_line:
            continue
        if "\n" not in blk and len(single_line) <= 100 and _TXT_HEADING_RE.match(single_line):
            if len(cur_sec) > 0:
                cur_sec = ET.SubElement(body, _fb2_tag("section"))
            t_el = ET.SubElement(cur_sec, _fb2_tag("title"))
            ET.SubElement(t_el, _fb2_tag("p")).text = single_line
        else:
            ET.SubElement(cur_sec, _fb2_tag("p")).text = single_line

    if len(body) == 0 or (len(body) == 1 and len(body[0]) == 0):
        if len(body) == 0:
            ET.SubElement(body, _fb2_tag("section"))
        ET.SubElement(body[0], _fb2_tag("p")).text = title

    return ET.tostring(fb2, encoding="utf-8", xml_declaration=True)
