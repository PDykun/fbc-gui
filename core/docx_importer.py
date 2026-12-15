"""Импортёр DOCX -> FB2 2.1 XML и обратная запись метаданных в docProps/core.xml."""

from __future__ import annotations

import os
import posixpath
import re
import stat
import tempfile
import xml.etree.ElementTree as ET
import zipfile

from core.doc_common import (
    DocImportError,
    _append_notes_and_binaries,
    _append_text_to_fb2_el,
    _build_fb2_shell,
    _infer_author_title_from_filename,
)
from core.epub_importer import (
    _IMAGE_MIMES,
    _MAX_SINGLE_ENTRY_BYTES,
    _MAX_TOTAL_UNCOMPRESSED_BYTES,
    _SAFE_ID_RE,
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
from core.fb2.common import XLINK_NS, logger
from core.fb2.xml_io import serialize_fb2_root, serialize_xml_with_namespaces
from core.fb2_genres import normalize_genre_list
from core.fs_utils import atomic_replace
from core.zip_security import ZipReadBudget, ZipSecurityError, normalize_safe_zip_path, read_zip_entry_streaming

_DC_NS = "http://purl.org/dc/elements/1.1/"
_CP_NS = "http://schemas.openxmlformats.org/package/2006/metadata/core-properties"
_DCTERMS_NS = "http://purl.org/dc/terms/"
_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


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
            return serialize_fb2_root(fb2)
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

            new_core_bytes = serialize_xml_with_namespaces(
                core_root,
                extra_ns={"cp": _CP_NS, "dc": _DC_NS, "dcterms": _DCTERMS_NS},
            )
            wrote_core = False
            repack_budget = ZipReadBudget(
                max_total_bytes=_MAX_TOTAL_UNCOMPRESSED_BYTES,
                max_entry_bytes=_MAX_SINGLE_ENTRY_BYTES,
            )
            with zipfile.ZipFile(tmp_docx, "w") as zout:
                for info in zin.infolist():
                    norm = normalize_safe_zip_path(info.filename)
                    if not norm:
                        continue
                    if norm.lower() == "docprops/core.xml":
                        zout.writestr(info.filename, new_core_bytes, compress_type=zipfile.ZIP_DEFLATED)
                        wrote_core = True
                    else:
                        try:
                            raw_entry = read_zip_entry_streaming(
                                zin, info, max_bytes=_MAX_SINGLE_ENTRY_BYTES, budget=repack_budget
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
