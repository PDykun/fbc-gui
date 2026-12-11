"""Встроенный импортёр EPUB / EPUB 3 -> FB2 2.1 XML и обратная запись метаданных/обложки в OPF."""

from __future__ import annotations

import base64
import os
import posixpath
import xml.etree.ElementTree as ET
import zipfile

from core.epub_opf import (  # noqa: F401
    _check_epub_drm,
    _find_opf_path,
    _get_opf_role,
    _parse_opf_package,
    _parse_toc_titles,
    detect_epub_format_badge,
)
from core.epub_writeback import (  # noqa: F401
    _unique_manifest_id,
    _update_opf_metadata_and_cover,
    save_epub_metadata_to_source,
)
from core.epub_xml_utils import (  # noqa: F401
    _ALLOWED_FONT_OBFUSCATION_ALGORITHMS,
    _DC_NS,
    _DOCTYPE_INTERNAL_TEXT_RE,
    _DOCTYPE_SIMPLE_TEXT_RE,
    _ENTITY_DECL_TEXT_RE,
    _EXT_BY_MIME,
    _FONT_EXTS,
    _HTML_ENTITY_RE,
    _IMAGE_MIMES,
    _MAX_SINGLE_ENTRY_BYTES,
    _MAX_TOTAL_UNCOMPRESSED_BYTES,
    _MAX_ZIP_ENTRIES,
    _OPF_NS,
    _SAFE_ID_RE,
    _WHITESPACE_RE,
    _XML_DECL_ENC_TEXT_RE,
    _XML_ENCODING_RE,
    _XML_INVALID_CHARS_RE,
    _XML_STD_ENTITIES,
    EpubDrmError,
    EpubError,
    _build_zip_index,
    _clean_text,
    _convert_image_for_fb2,
    _decode_xml_bytes,
    _fb2_tag,
    _has_unsafe_xml_prolog,
    _join_person_name,
    _local_name,
    _norm_zip_path,
    _normalize_lang,
    _read_zip_member,
    _replace_html_entities,
    _resolve_zip_href,
    _safe_parse_xml,
    _split_person_name,
    _strip_html_tags,
    _UnsafeXmlPrologError,
    _XmlPrologDone,
)
from core.fb2.common import XLINK_NS, logger
from core.fb2.xml_io import serialize_fb2_root
from core.zip_security import ZipReadBudget


class _EpubToFb2Builder:
    """Конвертер содержимого EPUB 2/3 в дерево FB2 2.1 XML."""

    def __init__(
        self,
        zf: zipfile.ZipFile,
        index: dict[str, zipfile.ZipInfo],
        pkg: dict,
        *,
        budget: ZipReadBudget | None = None,
    ):
        self.zf = zf
        self.index = index
        self.pkg = pkg
        self.budget = budget
        self.binaries: dict[str, tuple[str, bytes]] = {}
        self._path_to_bin_id: dict[str, str] = {}
        self.footnotes: dict[str, tuple[str, list[str]]] = {}
        self._note_ref_map: dict[tuple[str, str], str] = {}
        self._bin_counter = 0
        self._note_counter = 0

    def register_image(self, zip_path: str, mime_hint: str = "") -> str:
        norm = _norm_zip_path(zip_path)
        if not norm:
            return ""
        if norm in self._path_to_bin_id:
            return self._path_to_bin_id[norm]
        raw = _read_zip_member(self.zf, self.index, norm, budget=self.budget)
        if not raw:
            return ""
        ext = posixpath.splitext(norm)[1].lower()
        mime = mime_hint or _IMAGE_MIMES.get(ext, "")
        if mime == "image/svg+xml":
            return ""
        conv_bytes, conv_mime = _convert_image_for_fb2(raw, mime)
        self._bin_counter += 1
        base = _SAFE_ID_RE.sub("_", posixpath.basename(norm))
        if not base or not base[0].isalpha():
            base = f"img_{self._bin_counter}_{base}"
        bin_id = base
        while bin_id in self.binaries:
            self._bin_counter += 1
            bin_id = f"img_{self._bin_counter}_{base}"
        self.binaries[bin_id] = (conv_mime, conv_bytes)
        self._path_to_bin_id[norm] = bin_id
        return bin_id

    def _collect_footnotes_from_doc(self, doc_path: str, body_el: ET.Element) -> set[int]:
        """Находит EPUB 3 сноски (<aside epub:type='footnote|endnote|rearnote'>) и возвращает их id(elem)."""
        skip_ids: set[int] = set()
        for el in body_el.iter():
            ln = _local_name(el.tag)
            epub_type = ""
            for k, v in el.attrib.items():
                if _local_name(k) == "type":
                    epub_type = v.strip().lower()
            tokens = set(epub_type.split())
            is_note = (ln == "aside" and bool(tokens & {"footnote", "endnote", "rearnote"})) or (
                bool(tokens & {"footnote", "endnote", "rearnote"}) and el.attrib.get("id")
            )
            if not is_note:
                continue
            frag = el.attrib.get("id", "").strip()
            paras = [
                _clean_text("".join(p.itertext()))
                for p in el.iter()
                if _local_name(p.tag) in ("p", "li", "div") and p is not el
            ]
            paras = [p for p in paras if p]
            if not paras:
                whole = _clean_text("".join(el.itertext()))
                if whole:
                    paras = [whole]
            if not paras:
                continue
            self._note_counter += 1
            fb2_note_id = f"note_{self._note_counter}"
            if frag:
                self._note_ref_map[(doc_path, frag)] = fb2_note_id
            self.footnotes[fb2_note_id] = (str(self._note_counter), paras)
            skip_ids.add(id(el))
        return skip_ids

    def _append_inline(self, target: ET.Element, node: ET.Element, doc_path: str, doc_dir: str) -> None:
        """Рекурсивно переносит inline-содержимое XHTML в FB2 <p>."""

        def _add_text(parent: ET.Element, txt: str) -> None:
            if not txt:
                return
            cleaned = _XML_INVALID_CHARS_RE.sub("", txt)
            if not cleaned:
                return
            if len(parent) == 0:
                parent.text = (parent.text or "") + cleaned
            else:
                last = parent[-1]
                last.tail = (last.tail or "") + cleaned

        _add_text(target, node.text or "")
        for child in node:
            ln = _local_name(child.tag)
            if ln in ("script", "style"):
                _add_text(target, child.tail or "")
                continue
            if ln == "br":
                _add_text(target, " ")
                _add_text(target, child.tail or "")
                continue
            if ln in ("em", "i", "cite"):
                sub = ET.SubElement(target, _fb2_tag("emphasis"))
                self._append_inline(sub, child, doc_path, doc_dir)
                _add_text(target, child.tail or "")
                continue
            if ln in ("strong", "b"):
                sub = ET.SubElement(target, _fb2_tag("strong"))
                self._append_inline(sub, child, doc_path, doc_dir)
                _add_text(target, child.tail or "")
                continue
            if ln in ("s", "del", "strike"):
                sub = ET.SubElement(target, _fb2_tag("strikethrough"))
                self._append_inline(sub, child, doc_path, doc_dir)
                _add_text(target, child.tail or "")
                continue
            if ln == "sub":
                sub = ET.SubElement(target, _fb2_tag("sub"))
                self._append_inline(sub, child, doc_path, doc_dir)
                _add_text(target, child.tail or "")
                continue
            if ln == "sup":
                sub = ET.SubElement(target, _fb2_tag("sup"))
                self._append_inline(sub, child, doc_path, doc_dir)
                _add_text(target, child.tail or "")
                continue
            if ln == "code":
                sub = ET.SubElement(target, _fb2_tag("code"))
                self._append_inline(sub, child, doc_path, doc_dir)
                _add_text(target, child.tail or "")
                continue
            if ln == "a":
                href = child.attrib.get("href", "").strip()
                epub_type = ""
                for k, v in child.attrib.items():
                    if _local_name(k) == "type":
                        epub_type = v.strip().lower()
                is_noteref = "noteref" in epub_type.split()
                if href:
                    res_path, frag = _resolve_zip_href(doc_dir, href)
                    target_doc = res_path or doc_path
                    note_id = self._note_ref_map.get((target_doc, frag))
                    if note_id:
                        a_el = ET.SubElement(
                            target,
                            _fb2_tag("a"),
                            {f"{{{XLINK_NS}}}href": f"#{note_id}", "type": "note"},
                        )
                        self._append_inline(a_el, child, doc_path, doc_dir)
                        _add_text(target, child.tail or "")
                        continue
                    if is_noteref and frag:
                        a_el = ET.SubElement(
                            target,
                            _fb2_tag("a"),
                            {f"{{{XLINK_NS}}}href": f"#__pending__{target_doc}#{frag}", "type": "note"},
                        )
                        self._append_inline(a_el, child, doc_path, doc_dir)
                        _add_text(target, child.tail or "")
                        continue
                self._append_inline(target, child, doc_path, doc_dir)
                _add_text(target, child.tail or "")
                continue
            if ln in ("img", "image"):
                src = (
                    child.attrib.get("src")
                    or child.attrib.get(f"{{{XLINK_NS}}}href")
                    or child.attrib.get("href")
                    or ""
                )
                img_path, _ = _resolve_zip_href(doc_dir, src)
                if img_path:
                    bin_id = self.register_image(img_path)
                    if bin_id:
                        ET.SubElement(target, _fb2_tag("image"), {f"{{{XLINK_NS}}}href": f"#{bin_id}"})
                _add_text(target, child.tail or "")
                continue
            self._append_inline(target, child, doc_path, doc_dir)
            _add_text(target, child.tail or "")

    def _has_meaningful_content(self, el: ET.Element) -> bool:
        if _clean_text("".join(el.itertext())):
            return True
        return any(_local_name(ch.tag) == "image" for ch in el.iter())

    def _convert_blocks(
        self,
        parent_sec: ET.Element,
        container: ET.Element,
        doc_path: str,
        doc_dir: str,
        skip_ids: set[int],
        *,
        allow_title: bool = True,
    ) -> bool:
        """Конвертирует блочные элементы XHTML в дочерние элементы FB2 <section>."""
        has_title = False
        for child in container:
            if id(child) in skip_ids:
                continue
            ln = _local_name(child.tag)
            if ln in ("script", "style", "head", "nav"):
                continue
            if ln in ("h1", "h2", "h3", "h4", "h5", "h6"):
                txt = _clean_text("".join(child.itertext()))
                if not txt:
                    continue
                if allow_title and not has_title and len(parent_sec) == 0:
                    title_el = ET.SubElement(parent_sec, _fb2_tag("title"))
                    p_el = ET.SubElement(title_el, _fb2_tag("p"))
                    p_el.text = txt
                    has_title = True
                else:
                    sub_el = ET.SubElement(parent_sec, _fb2_tag("subtitle"))
                    sub_el.text = txt
                continue
            if ln == "p":
                p_el = ET.SubElement(parent_sec, _fb2_tag("p"))
                self._append_inline(p_el, child, doc_path, doc_dir)
                if not self._has_meaningful_content(p_el):
                    parent_sec.remove(p_el)
                continue
            if ln == "hr":
                ET.SubElement(parent_sec, _fb2_tag("empty-line"))
                continue
            if ln == "blockquote":
                cite_el = ET.SubElement(parent_sec, _fb2_tag("cite"))
                self._convert_blocks(cite_el, child, doc_path, doc_dir, skip_ids, allow_title=False)
                if len(cite_el) == 0:
                    txt = _clean_text("".join(child.itertext()))
                    if txt:
                        ET.SubElement(cite_el, _fb2_tag("p")).text = txt
                    else:
                        parent_sec.remove(cite_el)
                continue
            if ln in ("ul", "ol"):
                idx = 0
                for li in child:
                    if _local_name(li.tag) != "li":
                        continue
                    idx += 1
                    p_el = ET.SubElement(parent_sec, _fb2_tag("p"))
                    prefix = f"{idx}. " if ln == "ol" else "• "
                    p_el.text = prefix
                    self._append_inline(p_el, li, doc_path, doc_dir)
                    if not _clean_text("".join(p_el.itertext())).lstrip("•0123456789. "):
                        parent_sec.remove(p_el)
                continue
            if ln == "table":
                tbl = ET.SubElement(parent_sec, _fb2_tag("table"))
                for tr in child.iter():
                    if _local_name(tr.tag) != "tr":
                        continue
                    fb_tr = ET.SubElement(tbl, _fb2_tag("tr"))
                    for cell in tr:
                        cln = _local_name(cell.tag)
                        if cln not in ("td", "th"):
                            continue
                        fb_cell = ET.SubElement(fb_tr, _fb2_tag(cln))
                        self._append_inline(fb_cell, cell, doc_path, doc_dir)
                    if len(fb_tr) == 0:
                        tbl.remove(fb_tr)
                if len(tbl) == 0:
                    parent_sec.remove(tbl)
                continue
            if ln == "pre":
                raw_lines = "".join(child.itertext()).splitlines()
                for line in raw_lines:
                    cleaned = _XML_INVALID_CHARS_RE.sub("", line).rstrip()
                    if cleaned:
                        p_el = ET.SubElement(parent_sec, _fb2_tag("p"))
                        ET.SubElement(p_el, _fb2_tag("code")).text = cleaned
                continue
            if ln in ("img", "image"):
                src = (
                    child.attrib.get("src")
                    or child.attrib.get(f"{{{XLINK_NS}}}href")
                    or child.attrib.get("href")
                    or ""
                )
                img_path, _ = _resolve_zip_href(doc_dir, src)
                if img_path:
                    bin_id = self.register_image(img_path)
                    if bin_id:
                        ET.SubElement(parent_sec, _fb2_tag("image"), {f"{{{XLINK_NS}}}href": f"#{bin_id}"})
                continue
            if ln == "svg":
                for sub_el in child.iter():
                    if _local_name(sub_el.tag) == "image":
                        src = sub_el.attrib.get(f"{{{XLINK_NS}}}href") or sub_el.attrib.get("href") or ""
                        img_path, _ = _resolve_zip_href(doc_dir, src)
                        if img_path:
                            bin_id = self.register_image(img_path)
                            if bin_id:
                                ET.SubElement(parent_sec, _fb2_tag("image"), {f"{{{XLINK_NS}}}href": f"#{bin_id}"})
                continue
            if ln in ("div", "section", "article", "main", "header", "footer", "figure", "figcaption", "aside"):
                has_block_kids = any(
                    _local_name(k.tag)
                    in (
                        "p",
                        "div",
                        "section",
                        "article",
                        "h1",
                        "h2",
                        "h3",
                        "h4",
                        "h5",
                        "h6",
                        "ul",
                        "ol",
                        "table",
                        "blockquote",
                        "figure",
                        "pre",
                    )
                    for k in child
                )
                if has_block_kids:
                    if self._convert_blocks(
                        parent_sec,
                        child,
                        doc_path,
                        doc_dir,
                        skip_ids,
                        allow_title=allow_title and not has_title,
                    ):
                        has_title = True
                else:
                    p_el = ET.SubElement(parent_sec, _fb2_tag("p"))
                    self._append_inline(p_el, child, doc_path, doc_dir)
                    if not self._has_meaningful_content(p_el):
                        parent_sec.remove(p_el)
                continue
            txt = _clean_text("".join(child.itertext()))
            if txt:
                p_el = ET.SubElement(parent_sec, _fb2_tag("p"))
                self._append_inline(p_el, child, doc_path, doc_dir)
        return has_title

    def _resolve_pending_noterefs(self, root: ET.Element) -> None:
        href_attr = f"{{{XLINK_NS}}}href"
        for a_el in root.iter(_fb2_tag("a")):
            href = a_el.attrib.get(href_attr, "")
            if not href.startswith("#__pending__"):
                continue
            rest = href[len("#__pending__") :]
            if "#" in rest:
                doc_p, frag = rest.split("#", 1)
                note_id = self._note_ref_map.get((doc_p, frag))
                if note_id:
                    a_el.attrib[href_attr] = f"#{note_id}"
                    continue
            a_el.attrib.pop(href_attr, None)
            a_el.attrib.pop("type", None)

    def build_fb2_bytes(self, toc_titles: dict[str, str]) -> bytes:
        fb2 = ET.Element(_fb2_tag("FictionBook"))
        desc = ET.SubElement(fb2, _fb2_tag("description"))
        ti = ET.SubElement(desc, _fb2_tag("title-info"))

        genres = self.pkg.get("genres") or ["unrecognised"]
        for g in genres:
            ET.SubElement(ti, _fb2_tag("genre")).text = g

        authors = self.pkg.get("authors") or [("", "", "")]
        for first, mid, last in authors:
            au = ET.SubElement(ti, _fb2_tag("author"))
            if first:
                ET.SubElement(au, _fb2_tag("first-name")).text = first
            if mid:
                ET.SubElement(au, _fb2_tag("middle-name")).text = mid
            ET.SubElement(au, _fb2_tag("last-name")).text = last

        ET.SubElement(ti, _fb2_tag("book-title")).text = self.pkg.get("title") or ""

        annotation = self.pkg.get("annotation", "")
        if annotation:
            ann_el = ET.SubElement(ti, _fb2_tag("annotation"))
            for line in annotation.splitlines():
                if line.strip():
                    ET.SubElement(ann_el, _fb2_tag("p")).text = line.strip()

        ET.SubElement(ti, _fb2_tag("lang")).text = self.pkg.get("lang") or "ru"

        for first, mid, last in self.pkg.get("translators") or []:
            tr = ET.SubElement(ti, _fb2_tag("translator"))
            if first:
                ET.SubElement(tr, _fb2_tag("first-name")).text = first
            if mid:
                ET.SubElement(tr, _fb2_tag("middle-name")).text = mid
            if last:
                ET.SubElement(tr, _fb2_tag("last-name")).text = last

        cover_path = self.pkg.get("cover_path", "")
        cover_mime = self.pkg.get("cover_mime", "")
        spine_paths = list(self.pkg.get("spine_paths") or [])
        skip_first_cover_doc = False

        if not cover_path and spine_paths:
            first_raw = _read_zip_member(self.zf, self.index, spine_paths[0], budget=self.budget)
            if first_raw:
                try:
                    froot = _safe_parse_xml(first_raw, html_entities=True)
                    fbody = next((e for e in froot.iter() if _local_name(e.tag) == "body"), froot)
                    ftext = _clean_text("".join(fbody.itertext()))
                    first_name_low = posixpath.basename(spine_paths[0]).lower()
                    if not ftext or ("cover" in first_name_low and len(ftext) < 40):
                        fdir = posixpath.dirname(spine_paths[0])
                        for img_el in fbody.iter():
                            if _local_name(img_el.tag) in ("img", "image"):
                                src = (
                                    img_el.attrib.get("src")
                                    or img_el.attrib.get(f"{{{XLINK_NS}}}href")
                                    or img_el.attrib.get("href")
                                    or ""
                                )
                                cand, _ = _resolve_zip_href(fdir, src)
                                if cand:
                                    cover_path = cand
                                    skip_first_cover_doc = True
                                    break
                except Exception:
                    pass

        if cover_path:
            cover_bin_id = self.register_image(cover_path, cover_mime)
            if cover_bin_id:
                cp = ET.SubElement(ti, _fb2_tag("coverpage"))
                ET.SubElement(cp, _fb2_tag("image"), {f"{{{XLINK_NS}}}href": f"#{cover_bin_id}"})

        if self.pkg.get("series"):
            seq_attrib = {"name": self.pkg["series"]}
            if self.pkg.get("series_num"):
                seq_attrib["number"] = str(self.pkg["series_num"])
            ET.SubElement(ti, _fb2_tag("sequence"), seq_attrib)

        doc_info = ET.SubElement(desc, _fb2_tag("document-info"))
        ET.SubElement(doc_info, _fb2_tag("program-used")).text = "FBC GUI EPUB Importer"

        if self.pkg.get("publisher") or self.pkg.get("isbn"):
            pub_info = ET.SubElement(desc, _fb2_tag("publish-info"))
            if self.pkg.get("publisher"):
                ET.SubElement(pub_info, _fb2_tag("publisher")).text = self.pkg["publisher"]
            if self.pkg.get("isbn"):
                ET.SubElement(pub_info, _fb2_tag("isbn")).text = self.pkg["isbn"]

        body_el = ET.SubElement(fb2, _fb2_tag("body"))
        nav_path = self.pkg.get("nav_path", "")

        for idx, doc_path in enumerate(spine_paths):
            if idx == 0 and skip_first_cover_doc:
                continue
            if nav_path and doc_path == nav_path and len(spine_paths) > 1:
                continue
            raw_doc = _read_zip_member(self.zf, self.index, doc_path, budget=self.budget)
            if not raw_doc:
                continue
            try:
                doc_root = _safe_parse_xml(raw_doc, html_entities=True)
            except Exception as e:
                logger.warning("Пропущен повреждённый XHTML '%s' в EPUB: %s", doc_path, e)
                continue
            xbody = next((e for e in doc_root.iter() if _local_name(e.tag) == "body"), doc_root)
            doc_dir = posixpath.dirname(doc_path)
            skip_ids = self._collect_footnotes_from_doc(doc_path, xbody)

            sec = ET.SubElement(body_el, _fb2_tag("section"))
            has_title = self._convert_blocks(sec, xbody, doc_path, doc_dir, skip_ids, allow_title=True)
            if not has_title and doc_path in toc_titles and len(sec) > 0:
                title_el = ET.Element(_fb2_tag("title"))
                ET.SubElement(title_el, _fb2_tag("p")).text = toc_titles[doc_path]
                sec.insert(0, title_el)
            if len(sec) == 0:
                body_el.remove(sec)

        if len(body_el) == 0:
            sec = ET.SubElement(body_el, _fb2_tag("section"))
            ET.SubElement(sec, _fb2_tag("p")).text = self.pkg.get("title") or ""

        self._resolve_pending_noterefs(body_el)

        if self.footnotes:
            notes_body = ET.SubElement(fb2, _fb2_tag("body"), {"name": "notes"})
            for note_id, (note_title, paras) in self.footnotes.items():
                nsec = ET.SubElement(notes_body, _fb2_tag("section"), {"id": note_id})
                ntitle = ET.SubElement(nsec, _fb2_tag("title"))
                ET.SubElement(ntitle, _fb2_tag("p")).text = note_title
                for p_text in paras:
                    ET.SubElement(nsec, _fb2_tag("p")).text = p_text

        for bin_id, (mime, raw_bytes) in self.binaries.items():
            bin_el = ET.SubElement(fb2, _fb2_tag("binary"), {"id": bin_id, "content-type": mime})
            bin_el.text = base64.b64encode(raw_bytes).decode("ascii")

        return serialize_fb2_root(fb2)


def epub_to_fb2_bytes(filepath: str) -> bytes:
    """Конвертирует файл .epub (EPUB 2 / EPUB 3) в байты FB2 2.1 XML."""
    if not filepath or not os.path.isfile(filepath):
        raise EpubError(f"EPUB file not found: {filepath}")
    try:
        with zipfile.ZipFile(filepath, "r") as zf:
            budget = ZipReadBudget(
                max_total_bytes=_MAX_TOTAL_UNCOMPRESSED_BYTES,
                max_entry_bytes=_MAX_SINGLE_ENTRY_BYTES,
            )
            index = _build_zip_index(zf)
            _check_epub_drm(zf, index, budget=budget)
            opf_path = _find_opf_path(zf, index, budget=budget)
            pkg = _parse_opf_package(zf, index, opf_path, budget=budget)
            toc_titles = _parse_toc_titles(zf, index, pkg, budget=budget)
            builder = _EpubToFb2Builder(zf, index, pkg, budget=budget)
            return builder.build_fb2_bytes(toc_titles)
    except EpubError:
        raise
    except zipfile.BadZipFile as e:
        raise EpubError(f"Invalid EPUB archive: {e}") from e
    except Exception as e:
        raise EpubError(f"Failed to parse EPUB: {e}") from e
