"""Встроенный импортёр FictionBook 3 (.fb3, OPC ZIP) -> FB2 2.1 XML без внешних зависимостей."""

from __future__ import annotations

import base64
import io
import os
import posixpath
import urllib.parse
import xml.etree.ElementTree as ET
import zipfile

from core.doc_common import _append_text_to_fb2_el, _infer_author_title_from_filename
from core.epub_xml_utils import (
    _IMAGE_MIMES,
    _MAX_SINGLE_ENTRY_BYTES,
    _MAX_TOTAL_UNCOMPRESSED_BYTES,
    _MAX_ZIP_ENTRIES,
    _SAFE_ID_RE,
    _XML_INVALID_CHARS_RE,
    EpubError,
    _build_zip_index,
    _clean_text,
    _convert_image_for_fb2,
    _fb2_tag,
    _local_name,
    _norm_zip_path,
    _normalize_lang,
    _read_zip_member,
    _safe_parse_xml,
    _split_person_name,
)
from core.fb2.common import XLINK_NS, logger
from core.fb2.xml_io import serialize_fb2_root
from core.fb2_genres import KNOWN_GENRE_CODES, normalize_genre_list
from core.metadata_models import map_external_genres_to_fb2
from core.zip_security import ZipReadBudget, ZipSecurityError, validate_zip_entries_count

_DRM_FILE_PATHS = frozenset(
    {
        "meta-inf/encryption.xml",
        "meta-inf/rights.xml",
        "drm.xml",
        "fb3/drm.xml",
    }
)

_TABLE_ALLOWED_ATTRS = frozenset({"colspan", "rowspan", "align", "valign"})


class Fb3Error(RuntimeError):
    """Базовая ошибка разбора FB3."""


class Fb3DrmError(Fb3Error):
    """Книга FB3 защищена DRM или шифрованием и не может быть импортирована."""


def _sanitize_fb2_id(raw_id: str, prefix: str = "id") -> str:
    cleaned = _SAFE_ID_RE.sub("_", (raw_id or "").strip())
    if not cleaned:
        return ""
    if not cleaned[0].isalpha():
        cleaned = f"{prefix}_{cleaned}"
    return cleaned


def _rels_path_for_part(part_path: str) -> str:
    norm = _norm_zip_path(part_path)
    if not norm:
        return "_rels/.rels"
    part_dir, part_name = posixpath.split(norm)
    if part_dir:
        return f"{part_dir}/_rels/{part_name}.rels"
    return f"_rels/{part_name}.rels"


def _resolve_opc_target(part_path: str, target: str) -> str:
    """Разрешает OPC Target относительно part_path (или корня архива, если начинается с '/')."""
    raw = str(target or "").strip()
    if not raw or raw.startswith(("http://", "https://", "mailto:", "data:")):
        return ""
    if "#" in raw:
        raw = raw.split("#", 1)[0]
    raw = urllib.parse.unquote(raw).replace("\\", "/")
    if not raw:
        return ""
    if raw.startswith("/"):
        joined = posixpath.normpath(raw.lstrip("/"))
    else:
        base_dir = posixpath.dirname(_norm_zip_path(part_path))
        joined = posixpath.normpath(posixpath.join(base_dir, raw)) if base_dir else posixpath.normpath(raw)
    joined = joined.lstrip("/")
    if joined in ("", ".") or joined.startswith("../") or joined == "..":
        return ""
    return joined


def _parse_opc_rels(
    zf: zipfile.ZipFile,
    index: dict[str, zipfile.ZipInfo],
    rels_path: str,
    owner_part_path: str,
    *,
    budget: ZipReadBudget | None = None,
) -> list[dict[str, str]]:
    """Разбирает OPC .rels-файл в список словарей {id, type, target, resolved, external}."""
    raw = _read_zip_member(zf, index, rels_path, budget=budget)
    if not raw:
        return []
    try:
        root = _safe_parse_xml(raw)
    except EpubError as exc:
        raise Fb3Error(str(exc)) from exc
    except Exception as exc:
        logger.debug("Не удалось разобрать OPC rels '%s': %s", rels_path, exc)
        return []

    out: list[dict[str, str]] = []
    for el in root.iter():
        if _local_name(el.tag) != "relationship":
            continue
        rid = (el.attrib.get("Id") or el.attrib.get("id") or "").strip()
        rtype = (el.attrib.get("Type") or el.attrib.get("type") or "").strip()
        target = (el.attrib.get("Target") or el.attrib.get("target") or "").strip()
        target_mode = (el.attrib.get("TargetMode") or el.attrib.get("targetMode") or "").strip().lower()
        is_external = target_mode == "external" or target.lower().startswith(("http://", "https://", "mailto:"))
        resolved = "" if is_external else _resolve_opc_target(owner_part_path, target)
        out.append(
            {
                "id": rid,
                "type": rtype.lower(),
                "target": target,
                "resolved": resolved,
                "external": "1" if is_external else "",
            }
        )
    return out


def _check_fb3_drm(
    zf: zipfile.ZipFile,
    index: dict[str, zipfile.ZipInfo],
    root_rels: list[dict[str, str]],
) -> None:
    """Проверяет архив FB3 на шифрование ZIP и маркеры DRM."""
    for info in zf.infolist():
        if info.flag_bits & 0x1:
            raise Fb3DrmError("FB3 archive contains encrypted entries (DRM)")
    for drm_path in _DRM_FILE_PATHS:
        if drm_path in index:
            raise Fb3DrmError(f"FB3 archive contains DRM metadata ({drm_path})")
    for rel in root_rels:
        rtype = rel.get("type", "")
        if rtype.endswith("/encryption") or rtype.endswith("/drm"):
            raise Fb3DrmError("FB3 archive declares DRM/encryption relationship")


def _find_description_path(index: dict[str, zipfile.ZipInfo], root_rels: list[dict[str, str]]) -> str:
    for rel in root_rels:
        rtype = rel["type"]
        resolved = rel["resolved"]
        if not resolved:
            continue
        if (
            rtype.endswith("/book")
            or rtype.endswith("/fb3-description")
            or rtype.endswith("/description")
            or "fb3-description" in rtype
        ):
            if resolved in index or resolved.lower() in index:
                return resolved

    for candidate in ("fb3/description.xml", "description.xml"):
        if candidate in index:
            return candidate

    for path_key in index:
        if path_key.endswith("description.xml") and "_rels/" not in path_key:
            return path_key
    return ""


def _find_body_and_cover_paths(
    index: dict[str, zipfile.ZipInfo],
    root_rels: list[dict[str, str]],
    desc_rels: list[dict[str, str]],
) -> tuple[str, str]:
    body_path = ""
    cover_path = ""

    for rel in desc_rels + root_rels:
        rtype = rel["type"]
        resolved = rel["resolved"]
        if not resolved or (resolved not in index and resolved.lower() not in index):
            continue
        if not body_path and (
            rtype.endswith("/body") or rtype.endswith("/fb3-body") or "fb3-body" in rtype
        ):
            body_path = resolved
        if not cover_path and (rtype.endswith("/thumbnail") or rtype.endswith("/cover")):
            cover_path = resolved

    if not body_path:
        for candidate in ("fb3/body.xml", "body.xml"):
            if candidate in index:
                body_path = candidate
                break
    if not body_path:
        for path_key in index:
            if path_key.endswith("body.xml") and "_rels/" not in path_key:
                body_path = path_key
                break

    return body_path, cover_path


def _extract_person_tuple(subject_el: ET.Element) -> tuple[str, str, str]:
    first = ""
    mid = ""
    last = ""
    nickname = ""
    title_main = ""
    for ch in subject_el:
        ln = _local_name(ch.tag)
        if ln == "first-name":
            first = _clean_text("".join(ch.itertext()))
        elif ln == "middle-name":
            mid = _clean_text("".join(ch.itertext()))
        elif ln == "last-name":
            last = _clean_text("".join(ch.itertext()))
        elif ln == "nickname":
            nickname = _clean_text("".join(ch.itertext()))
        elif ln == "title":
            main_el = next((sub for sub in ch if _local_name(sub.tag) == "main"), None)
            title_main = _clean_text("".join((main_el if main_el is not None else ch).itertext()))
    if first or mid or last:
        return first, mid, last
    if title_main:
        return _split_person_name(title_main)
    if nickname:
        return "", "", nickname
    return "", "", ""


def _collect_sequence_el(seq_el: ET.Element, out: list[tuple[str, str]]) -> None:
    """Рекурсивно собирает <sequence>, сохраняя вложенные подсерии и приоритет серии с номером."""
    name = _clean_text(seq_el.attrib.get("name", ""))
    num = _clean_text(seq_el.attrib.get("number", ""))
    nested: list[tuple[str, str]] = []
    for ch in seq_el:
        if _local_name(ch.tag) == "sequence":
            _collect_sequence_el(ch, nested)
    if nested:
        if name and num:
            out.append((name, num))
            out.extend(nested)
        else:
            out.extend(nested)
            if name and not any(s_name == name for s_name, _ in nested):
                out.append((name, ""))
    elif name:
        out.append((name, num))


def _map_fb3_genres(raw_subjects: list[str]) -> list[str]:
    if not raw_subjects:
        return ["unrecognised"]
    mapped: list[str] = []
    for raw in raw_subjects:
        norm = raw.strip().lower()
        if not norm:
            continue
        if norm in KNOWN_GENRE_CODES:
            mapped.append(norm)
            continue
        ext_mapped = map_external_genres_to_fb2([raw])
        if ext_mapped:
            mapped.extend(ext_mapped)
        else:
            mapped.append(norm)
    result = normalize_genre_list(mapped)
    return result or ["unrecognised"]


def _parse_fb3_description(desc_root: ET.Element) -> dict:
    """Извлекает метаданные книги из корня <fb3-description>."""
    meta: dict = {
        "title": "",
        "authors": [],
        "translators": [],
        "genres": [],
        "lang": "ru",
        "src_lang": "",
        "date": "",
        "date_value": "",
        "annotation_paras": [],
        "sequences": [],
        "publisher": "",
        "city": "",
        "year": "",
        "isbn": "",
        "doc_id": _clean_text(desc_root.attrib.get("id", "")),
    }

    raw_subjects: list[str] = []
    fallback_authors: list[tuple[str, str, str]] = []

    for ch in desc_root:
        ln = _local_name(ch.tag)
        if ln == "title":
            main_txt = ""
            sub_txt = ""
            for tsub in ch:
                tln = _local_name(tsub.tag)
                if tln == "main" and not main_txt:
                    main_txt = _clean_text("".join(tsub.itertext()))
                elif tln == "sub" and not sub_txt:
                    sub_txt = _clean_text("".join(tsub.itertext()))
            if not main_txt:
                main_txt = _clean_text("".join(ch.itertext()))
            if main_txt and sub_txt and sub_txt.lower() not in main_txt.lower():
                meta["title"] = f"{main_txt}: {sub_txt}"
            else:
                meta["title"] = main_txt
        elif ln == "lang":
            lang_val = _clean_text("".join(ch.itertext()))
            if lang_val:
                meta["lang"] = _normalize_lang(lang_val)
        elif ln == "written":
            for wsub in ch:
                wln = _local_name(wsub.tag)
                if wln == "lang" and not meta["src_lang"]:
                    slang = _clean_text("".join(wsub.itertext()))
                    if slang:
                        meta["src_lang"] = _normalize_lang(slang)
                elif wln == "date" and not meta["date"] and not meta["date_value"]:
                    d_val = _clean_text(wsub.attrib.get("value", ""))
                    d_txt = _clean_text("".join(wsub.itertext()))
                    if d_val:
                        meta["date_value"] = d_val
                    meta["date"] = d_txt or d_val
        elif ln == "fb3-relations":
            for rel_el in ch:
                if _local_name(rel_el.tag) != "subject":
                    continue
                link_role = (rel_el.attrib.get("link") or "").strip().lower()
                person = _extract_person_tuple(rel_el)
                if not any(person):
                    continue
                if link_role in ("author", "coauthor"):
                    meta["authors"].append(person)
                elif link_role == "translator":
                    meta["translators"].append(person)
                elif link_role in ("compiler", "editor", ""):
                    fallback_authors.append(person)
        elif ln == "fb3-classification":
            for csub in ch:
                if _local_name(csub.tag) == "subject":
                    s_txt = _clean_text("".join(csub.itertext()))
                    if s_txt:
                        raw_subjects.append(s_txt)
        elif ln == "sequence":
            _collect_sequence_el(ch, meta["sequences"])
        elif ln == "annotation":
            paras: list[str] = []
            for p_el in ch.iter():
                if _local_name(p_el.tag) in ("p", "li"):
                    ptxt = _clean_text("".join(p_el.itertext()))
                    if ptxt:
                        paras.append(ptxt)
            if not paras:
                whole = _clean_text("".join(ch.itertext()))
                if whole:
                    paras.append(whole)
            meta["annotation_paras"].extend(paras)
        elif ln == "paper-publish-info":
            for psub in ch:
                pln = _local_name(psub.tag)
                val = _clean_text("".join(psub.itertext()))
                if not val:
                    continue
                if pln == "publisher" and not meta["publisher"]:
                    meta["publisher"] = val
                elif pln == "city" and not meta["city"]:
                    meta["city"] = val
                elif pln == "year" and not meta["year"]:
                    meta["year"] = val
                elif pln == "isbn" and not meta["isbn"]:
                    meta["isbn"] = val

    if not meta["authors"] and fallback_authors:
        meta["authors"] = fallback_authors
    meta["genres"] = _map_fb3_genres(raw_subjects)
    return meta


class _Fb3ToFb2Builder:
    """Конвертер содержимого FB3 (OPC ZIP) в дерево FB2 2.1 XML."""

    def __init__(
        self,
        zf: zipfile.ZipFile,
        index: dict[str, zipfile.ZipInfo],
        meta: dict,
        body_path: str,
        cover_path: str,
        body_rels: list[dict[str, str]],
        *,
        budget: ZipReadBudget | None = None,
    ) -> None:
        self.zf = zf
        self.index = index
        self.meta = meta
        self.body_path = body_path
        self.body_dir = posixpath.dirname(_norm_zip_path(body_path))
        self.cover_path = cover_path
        self.budget = budget

        self._rid_to_path: dict[str, str] = {}
        self._rid_to_external: dict[str, str] = {}
        for rel in body_rels:
            rid = rel.get("id", "")
            if not rid:
                continue
            if rel.get("external"):
                self._rid_to_external[rid] = rel.get("target", "")
            elif rel.get("resolved"):
                self._rid_to_path[rid] = rel["resolved"]

        self.binaries: dict[str, tuple[str, bytes]] = {}
        self._path_to_bin_id: dict[str, str] = {}
        self._bin_counter = 0

        self._raw_notebodies: dict[str, ET.Element] = {}
        self._note_id_map: dict[str, str] = {}
        self._note_elements: list[tuple[str, str, ET.Element]] = []
        self._note_counter = 0

        self._used_ids: set[str] = set()
        self._id_map: dict[str, str] = {}
        self._pending_internal_links: list[tuple[ET.Element, str]] = []

    def register_image(self, zip_path: str) -> str:
        norm = _norm_zip_path(zip_path)
        if not norm:
            return ""
        if norm in self._path_to_bin_id:
            return self._path_to_bin_id[norm]
        try:
            raw = _read_zip_member(self.zf, self.index, norm, budget=self.budget)
        except EpubError as exc:
            raise Fb3Error(str(exc)) from exc
        if not raw:
            return ""
        ext = posixpath.splitext(norm)[1].lower()
        mime = _IMAGE_MIMES.get(ext, "")
        if mime == "image/svg+xml":
            return ""
        try:
            conv_bytes, conv_mime = _convert_image_for_fb2(raw, mime)
        except ValueError as exc:
            raise Fb3Error(f"Unsafe image inside FB3 ({norm}): {exc}") from exc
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

    def _resolve_img_src(self, src: str) -> str:
        key = (src or "").strip()
        if not key:
            return ""
        if key in self._rid_to_path:
            return self._rid_to_path[key]
        if key.startswith("#") and key[1:] in self._rid_to_path:
            return self._rid_to_path[key[1:]]
        return _resolve_opc_target(self.body_path, key)

    def _collect_notebodies(self, body_root: ET.Element) -> set[int]:
        skip_ids: set[int] = set()
        for el in body_root.iter():
            ln = _local_name(el.tag)
            if ln == "notes":
                skip_ids.add(id(el))
            elif ln == "notebody":
                skip_ids.add(id(el))
                orig_id = (el.attrib.get("id") or "").strip()
                if orig_id and orig_id not in self._raw_notebodies:
                    self._raw_notebodies[orig_id] = el
        return skip_ids

    def _ensure_note_registered(self, orig_id: str) -> str:
        clean_orig = (orig_id or "").strip().lstrip("#")
        if not clean_orig or clean_orig not in self._raw_notebodies:
            return ""
        if clean_orig in self._note_id_map:
            return self._note_id_map[clean_orig]
        self._note_counter += 1
        fb2_id = _sanitize_fb2_id(clean_orig, prefix="note") or f"note_{self._note_counter}"
        while fb2_id in self._note_id_map.values():
            fb2_id = f"note_{self._note_counter}_{fb2_id}"
        self._note_id_map[clean_orig] = fb2_id
        self._note_elements.append((fb2_id, str(self._note_counter), self._raw_notebodies[clean_orig]))
        return fb2_id

    def _register_target_id(self, raw_id: str, *, prefix: str = "id") -> str:
        clean_orig = (raw_id or "").strip().lstrip("#")
        if not clean_orig:
            return ""
        if clean_orig in self._id_map:
            return self._id_map[clean_orig]
        base = _sanitize_fb2_id(clean_orig, prefix=prefix)
        if not base:
            return ""
        candidate = base
        suffix = 2
        while candidate in self._used_ids:
            candidate = f"{base}_{suffix}"
            suffix += 1
        self._used_ids.add(candidate)
        self._id_map[clean_orig] = candidate
        return candidate

    def _assign_element_id(self, fb2_el: ET.Element, fb3_node: ET.Element, *, prefix: str = "id") -> None:
        raw_id = (fb3_node.attrib.get("id") or "").strip()
        if not raw_id:
            return
        safe_id = self._register_target_id(raw_id, prefix=prefix)
        if safe_id:
            fb2_el.set("id", safe_id)

    def _create_image_el(self, parent: ET.Element, node: ET.Element, *, inline: bool = False) -> ET.Element | None:
        src = (
            node.attrib.get("src")
            or node.attrib.get(f"{{{XLINK_NS}}}href")
            or node.attrib.get("href")
            or ""
        )
        img_path = self._resolve_img_src(src)
        if not img_path:
            return None
        bin_id = self.register_image(img_path)
        if not bin_id:
            return None
        attrs = {f"{{{XLINK_NS}}}href": f"#{bin_id}"}
        alt_txt = _clean_text(node.attrib.get("alt", ""))
        if alt_txt:
            attrs["alt"] = alt_txt
        container = parent
        if not inline and _local_name(parent.tag) in ("cite", "epigraph"):
            container = ET.SubElement(parent, _fb2_tag("p"))
        return ET.SubElement(container, _fb2_tag("image"), attrs)

    def _has_meaningful_content(self, el: ET.Element) -> bool:
        if _clean_text("".join(el.itertext())):
            return True
        return any(_local_name(ch.tag) == "image" for ch in el.iter())

    def _append_inline(self, target: ET.Element, node: ET.Element, *, block_owner: ET.Element | None = None) -> None:
        owner = block_owner if block_owner is not None else target
        _append_text_to_fb2_el(target, node.text or "")
        for child in node:
            ln = _local_name(child.tag)
            if ln == "br":
                _append_text_to_fb2_el(target, " ")
                _append_text_to_fb2_el(target, child.tail or "")
                continue
            if ln in ("strong", "b"):
                sub = ET.SubElement(target, _fb2_tag("strong"))
                self._append_inline(sub, child, block_owner=owner)
                _append_text_to_fb2_el(target, child.tail or "")
                continue
            if ln in ("em", "emphasis", "i"):
                sub = ET.SubElement(target, _fb2_tag("emphasis"))
                self._append_inline(sub, child, block_owner=owner)
                _append_text_to_fb2_el(target, child.tail or "")
                continue
            if ln in ("strikethrough", "s", "del"):
                sub = ET.SubElement(target, _fb2_tag("strikethrough"))
                self._append_inline(sub, child, block_owner=owner)
                _append_text_to_fb2_el(target, child.tail or "")
                continue
            if ln in ("underline", "u"):
                sub = ET.SubElement(target, _fb2_tag("style"), {"name": "underline"})
                self._append_inline(sub, child, block_owner=owner)
                _append_text_to_fb2_el(target, child.tail or "")
                continue
            if ln == "spacing":
                sub = ET.SubElement(target, _fb2_tag("style"), {"name": "spacing"})
                self._append_inline(sub, child, block_owner=owner)
                _append_text_to_fb2_el(target, child.tail or "")
                continue
            if ln == "smallcaps":
                sub = ET.SubElement(target, _fb2_tag("style"), {"name": "smallcaps"})
                self._append_inline(sub, child, block_owner=owner)
                _append_text_to_fb2_el(target, child.tail or "")
                continue
            if ln == "style":
                style_name = _clean_text(child.attrib.get("name", "")) or "style"
                sub = ET.SubElement(target, _fb2_tag("style"), {"name": style_name})
                self._append_inline(sub, child, block_owner=owner)
                _append_text_to_fb2_el(target, child.tail or "")
                continue
            if ln == "marker":
                raw_mid = (child.attrib.get("id") or "").strip()
                if raw_mid:
                    existing_id = owner.attrib.get("id", "").strip()
                    if existing_id:
                        self._id_map.setdefault(raw_mid, existing_id)
                    else:
                        safe_mid = self._register_target_id(raw_mid, prefix="m")
                        if safe_mid:
                            owner.set("id", safe_mid)
                self._append_inline(target, child, block_owner=owner)
                _append_text_to_fb2_el(target, child.tail or "")
                continue
            if ln == "sub":
                sub = ET.SubElement(target, _fb2_tag("sub"))
                self._append_inline(sub, child, block_owner=owner)
                _append_text_to_fb2_el(target, child.tail or "")
                continue
            if ln == "sup":
                sub = ET.SubElement(target, _fb2_tag("sup"))
                self._append_inline(sub, child, block_owner=owner)
                _append_text_to_fb2_el(target, child.tail or "")
                continue
            if ln == "code":
                sub = ET.SubElement(target, _fb2_tag("code"))
                self._append_inline(sub, child, block_owner=owner)
                _append_text_to_fb2_el(target, child.tail or "")
                continue
            if ln == "note":
                href = (
                    child.attrib.get("href")
                    or child.attrib.get(f"{{{XLINK_NS}}}href")
                    or ""
                ).strip()
                fb2_note_id = self._ensure_note_registered(href)
                if fb2_note_id:
                    a_el = ET.SubElement(
                        target,
                        _fb2_tag("a"),
                        {f"{{{XLINK_NS}}}href": f"#{fb2_note_id}", "type": "note"},
                    )
                    self._append_inline(a_el, child, block_owner=owner)
                    if not _clean_text("".join(a_el.itertext())):
                        a_el.text = f"[{self._note_counter}]"
                else:
                    self._append_inline(target, child, block_owner=owner)
                _append_text_to_fb2_el(target, child.tail or "")
                continue
            if ln == "a":
                href = (
                    child.attrib.get("href")
                    or child.attrib.get(f"{{{XLINK_NS}}}href")
                    or ""
                ).strip()
                resolved_href = ""
                is_note = False
                pending_frag = ""
                if href in self._rid_to_external:
                    resolved_href = self._rid_to_external[href]
                elif href.lower().startswith(("http://", "https://", "mailto:")):
                    resolved_href = href
                elif href.startswith("#"):
                    raw_frag = href[1:].strip()
                    note_id = self._ensure_note_registered(href)
                    if note_id:
                        resolved_href = f"#{note_id}"
                        is_note = True
                    elif raw_frag:
                        mapped_id = self._id_map.get(raw_frag) or _sanitize_fb2_id(raw_frag)
                        if mapped_id:
                            resolved_href = f"#{mapped_id}"
                            pending_frag = raw_frag
                if resolved_href:
                    attrs = {f"{{{XLINK_NS}}}href": resolved_href}
                    if is_note:
                        attrs["type"] = "note"
                    a_el = ET.SubElement(target, _fb2_tag("a"), attrs)
                    if pending_frag:
                        self._pending_internal_links.append((a_el, pending_frag))
                    self._append_inline(a_el, child, block_owner=owner)
                else:
                    self._append_inline(target, child, block_owner=owner)
                _append_text_to_fb2_el(target, child.tail or "")
                continue
            if ln in ("img", "image"):
                self._create_image_el(target, child, inline=True)
                _append_text_to_fb2_el(target, child.tail or "")
                continue
            self._append_inline(target, child, block_owner=owner)
            _append_text_to_fb2_el(target, child.tail or "")

    def _convert_title_el(self, parent: ET.Element, title_node: ET.Element, *, as_subtitle: bool = False) -> None:
        if as_subtitle:
            txt = _clean_text("".join(title_node.itertext()))
            if txt:
                ET.SubElement(parent, _fb2_tag("subtitle")).text = txt
            return
        t_el = ET.SubElement(parent, _fb2_tag("title"))
        has_p = False
        for ch in title_node:
            cln = _local_name(ch.tag)
            if cln == "p":
                p_el = ET.SubElement(t_el, _fb2_tag("p"))
                self._append_inline(p_el, ch)
                if self._has_meaningful_content(p_el):
                    has_p = True
                else:
                    t_el.remove(p_el)
            elif cln in ("br", "empty-line"):
                ET.SubElement(t_el, _fb2_tag("empty-line"))
        if not has_p:
            txt = _clean_text("".join(title_node.itertext()))
            if txt:
                ET.SubElement(t_el, _fb2_tag("p")).text = txt
            else:
                parent.remove(t_el)

    def _convert_poem(self, parent: ET.Element, poem_node: ET.Element) -> None:
        poem_el = ET.SubElement(parent, _fb2_tag("poem"))
        for ch in poem_node:
            cln = _local_name(ch.tag)
            if cln == "title":
                self._convert_title_el(poem_el, ch)
            elif cln == "epigraph":
                self._convert_epigraph(poem_el, ch)
            elif cln == "stanza":
                st_el = ET.SubElement(poem_el, _fb2_tag("stanza"))
                for sub in ch:
                    sln = _local_name(sub.tag)
                    if sln == "title":
                        self._convert_title_el(st_el, sub)
                    elif sln == "subtitle":
                        txt = _clean_text("".join(sub.itertext()))
                        if txt:
                            ET.SubElement(st_el, _fb2_tag("subtitle")).text = txt
                    elif sln in ("v", "p"):
                        v_el = ET.SubElement(st_el, _fb2_tag("v"))
                        self._append_inline(v_el, sub)
                        if not self._has_meaningful_content(v_el):
                            st_el.remove(v_el)
                if len(st_el) == 0:
                    poem_el.remove(st_el)
            elif cln in ("v", "p"):
                st_el = ET.SubElement(poem_el, _fb2_tag("stanza"))
                v_el = ET.SubElement(st_el, _fb2_tag("v"))
                self._append_inline(v_el, ch)
                if not self._has_meaningful_content(v_el):
                    poem_el.remove(st_el)
            elif cln == "text-author":
                ta_el = ET.SubElement(poem_el, _fb2_tag("text-author"))
                self._append_inline(ta_el, ch)
                if not self._has_meaningful_content(ta_el):
                    poem_el.remove(ta_el)
            elif cln == "date":
                txt = _clean_text("".join(ch.itertext()))
                if txt:
                    ET.SubElement(poem_el, _fb2_tag("date")).text = txt
        if len(poem_el) == 0:
            parent.remove(poem_el)

    def _convert_epigraph(self, parent: ET.Element, epi_node: ET.Element) -> None:
        epi_el = ET.SubElement(parent, _fb2_tag("epigraph"))
        self._convert_blocks(epi_el, epi_node, skip_ids=set(), allow_title=False, allow_text_author=True)
        if len(epi_el) == 0:
            parent.remove(epi_el)

    def _convert_table(self, parent: ET.Element, tbl_node: ET.Element) -> None:
        tbl_el = ET.SubElement(parent, _fb2_tag("table"))
        for tr in tbl_node.iter():
            if _local_name(tr.tag) != "tr":
                continue
            tr_attrs = {}
            if "align" in tr.attrib:
                tr_attrs["align"] = tr.attrib["align"]
            fb_tr = ET.SubElement(tbl_el, _fb2_tag("tr"), tr_attrs)
            for cell in tr:
                cln = _local_name(cell.tag)
                if cln not in ("td", "th"):
                    continue
                cell_attrs = {k: v for k, v in cell.attrib.items() if k in _TABLE_ALLOWED_ATTRS and v}
                fb_cell = ET.SubElement(fb_tr, _fb2_tag(cln), cell_attrs)
                p_kids = [c for c in cell if _local_name(c.tag) == "p"]
                if p_kids:
                    for idx, pk in enumerate(p_kids):
                        if idx > 0:
                            _append_text_to_fb2_el(fb_cell, " ")
                        self._append_inline(fb_cell, pk)
                else:
                    self._append_inline(fb_cell, cell)
            if len(fb_tr) == 0:
                tbl_el.remove(fb_tr)
        if len(tbl_el) == 0:
            parent.remove(tbl_el)

    def _convert_figure(self, parent: ET.Element, fig_node: ET.Element, skip_ids: set[int]) -> None:
        for ch in fig_node:
            if id(ch) in skip_ids:
                continue
            cln = _local_name(ch.tag)
            if cln in ("img", "image"):
                self._create_image_el(parent, ch, inline=False)
            elif cln in ("figcaption", "caption", "title", "p"):
                p_el = ET.SubElement(parent, _fb2_tag("p"))
                self._assign_element_id(p_el, ch)
                em_el = ET.SubElement(p_el, _fb2_tag("emphasis"))
                self._append_inline(em_el, ch, block_owner=p_el)
                if not self._has_meaningful_content(p_el):
                    parent.remove(p_el)
            else:
                self._convert_blocks(parent, ch, skip_ids, allow_title=False, allow_sections=False)

    def _convert_blocks(
        self,
        parent: ET.Element,
        container: ET.Element,
        skip_ids: set[int],
        *,
        allow_title: bool = True,
        allow_text_author: bool = False,
        allow_sections: bool = False,
    ) -> None:
        has_title = False
        for child in container:
            if id(child) in skip_ids:
                continue
            ln = _local_name(child.tag)
            if ln in ("notes", "notebody"):
                continue
            if ln == "section":
                if allow_sections:
                    sub_sec = ET.SubElement(parent, _fb2_tag("section"))
                    self._assign_element_id(sub_sec, child)
                    self._convert_blocks(sub_sec, child, skip_ids, allow_title=True, allow_sections=True)
                    if len(sub_sec) == 0:
                        parent.remove(sub_sec)
                else:
                    self._convert_blocks(
                        parent,
                        child,
                        skip_ids,
                        allow_title=False,
                        allow_text_author=allow_text_author,
                        allow_sections=False,
                    )
                continue
            if ln == "title":
                can_be_title = allow_title and not has_title and len(parent) == 0
                self._convert_title_el(parent, child, as_subtitle=not can_be_title)
                if can_be_title:
                    has_title = True
                continue
            if ln == "subtitle":
                sub_el = ET.SubElement(parent, _fb2_tag("subtitle"))
                self._assign_element_id(sub_el, child)
                self._append_inline(sub_el, child, block_owner=sub_el)
                if not self._has_meaningful_content(sub_el):
                    parent.remove(sub_el)
                continue
            if ln == "p":
                p_el = ET.SubElement(parent, _fb2_tag("p"))
                self._assign_element_id(p_el, child)
                self._append_inline(p_el, child, block_owner=p_el)
                if not self._has_meaningful_content(p_el):
                    parent.remove(p_el)
                continue
            if ln in ("br", "empty-line"):
                ET.SubElement(parent, _fb2_tag("empty-line"))
                continue
            if ln == "epigraph":
                self._convert_epigraph(parent, child)
                continue
            if ln in ("blockquote", "cite", "float"):
                cite_el = ET.SubElement(parent, _fb2_tag("cite"))
                self._assign_element_id(cite_el, child)
                self._convert_blocks(cite_el, child, skip_ids, allow_title=False, allow_text_author=True)
                if len(cite_el) == 0:
                    parent.remove(cite_el)
                continue
            if ln == "figure":
                self._convert_figure(parent, child, skip_ids)
                continue
            if ln == "poem":
                self._convert_poem(parent, child)
                continue
            if ln == "text-author":
                if allow_text_author:
                    ta_el = ET.SubElement(parent, _fb2_tag("text-author"))
                    self._append_inline(ta_el, child, block_owner=ta_el)
                    if not self._has_meaningful_content(ta_el):
                        parent.remove(ta_el)
                else:
                    p_el = ET.SubElement(parent, _fb2_tag("p"))
                    em = ET.SubElement(p_el, _fb2_tag("emphasis"))
                    self._append_inline(em, child, block_owner=p_el)
                    if not self._has_meaningful_content(p_el):
                        parent.remove(p_el)
                continue
            if ln in ("ul", "ol"):
                idx = 0
                for li in child:
                    if _local_name(li.tag) != "li":
                        continue
                    idx += 1
                    p_el = ET.SubElement(parent, _fb2_tag("p"))
                    self._assign_element_id(p_el, li)
                    p_el.text = f"{idx}. " if ln == "ol" else "• "
                    self._append_inline(p_el, li, block_owner=p_el)
                    if not _clean_text("".join(p_el.itertext())).lstrip("•0123456789. ") and not any(
                        _local_name(k.tag) == "image" for k in p_el.iter()
                    ):
                        parent.remove(p_el)
                continue
            if ln == "table":
                self._convert_table(parent, child)
                continue
            if ln == "pre":
                for line in "".join(child.itertext()).splitlines():
                    cleaned = _XML_INVALID_CHARS_RE.sub("", line).rstrip()
                    if cleaned:
                        p_el = ET.SubElement(parent, _fb2_tag("p"))
                        ET.SubElement(p_el, _fb2_tag("code")).text = cleaned
                continue
            if ln in ("img", "image"):
                self._create_image_el(parent, child, inline=False)
                continue
            if ln in ("div", "subscription", "div-block"):
                self._convert_blocks(
                    parent,
                    child,
                    skip_ids,
                    allow_title=False,
                    allow_text_author=allow_text_author,
                    allow_sections=allow_sections,
                )
                continue
            txt = _clean_text("".join(child.itertext()))
            if txt:
                p_el = ET.SubElement(parent, _fb2_tag("p"))
                self._assign_element_id(p_el, child)
                self._append_inline(p_el, child, block_owner=p_el)

    def build_fb2_bytes(self, body_root: ET.Element | None) -> bytes:
        fb2 = ET.Element(_fb2_tag("FictionBook"))
        desc = ET.SubElement(fb2, _fb2_tag("description"))
        ti = ET.SubElement(desc, _fb2_tag("title-info"))

        for g in self.meta.get("genres") or ["unrecognised"]:
            ET.SubElement(ti, _fb2_tag("genre")).text = g

        for first, mid, last in self.meta.get("authors") or [("", "", "")]:
            au = ET.SubElement(ti, _fb2_tag("author"))
            if first:
                ET.SubElement(au, _fb2_tag("first-name")).text = first
            if mid:
                ET.SubElement(au, _fb2_tag("middle-name")).text = mid
            ET.SubElement(au, _fb2_tag("last-name")).text = last

        ET.SubElement(ti, _fb2_tag("book-title")).text = self.meta.get("title") or ""

        ann_paras = self.meta.get("annotation_paras") or []
        if ann_paras:
            ann_el = ET.SubElement(ti, _fb2_tag("annotation"))
            for p_txt in ann_paras:
                ET.SubElement(ann_el, _fb2_tag("p")).text = p_txt

        if self.meta.get("date") or self.meta.get("date_value"):
            date_attrs = {"value": self.meta["date_value"]} if self.meta.get("date_value") else {}
            date_el = ET.SubElement(ti, _fb2_tag("date"), date_attrs)
            date_el.text = self.meta.get("date") or self.meta.get("date_value") or ""

        if self.cover_path:
            cover_bin_id = self.register_image(self.cover_path)
            if cover_bin_id:
                cp = ET.SubElement(ti, _fb2_tag("coverpage"))
                ET.SubElement(cp, _fb2_tag("image"), {f"{{{XLINK_NS}}}href": f"#{cover_bin_id}"})

        ET.SubElement(ti, _fb2_tag("lang")).text = self.meta.get("lang") or "ru"
        if self.meta.get("src_lang"):
            ET.SubElement(ti, _fb2_tag("src-lang")).text = self.meta["src_lang"]

        for first, mid, last in self.meta.get("translators") or []:
            tr = ET.SubElement(ti, _fb2_tag("translator"))
            if first:
                ET.SubElement(tr, _fb2_tag("first-name")).text = first
            if mid:
                ET.SubElement(tr, _fb2_tag("middle-name")).text = mid
            ET.SubElement(tr, _fb2_tag("last-name")).text = last

        for seq_name, seq_num in self.meta.get("sequences") or []:
            seq_attrs = {"name": seq_name}
            if seq_num:
                seq_attrs["number"] = str(seq_num)
            ET.SubElement(ti, _fb2_tag("sequence"), seq_attrs)

        doc_info = ET.SubElement(desc, _fb2_tag("document-info"))
        ET.SubElement(doc_info, _fb2_tag("program-used")).text = "FBC GUI FB3 Importer"
        if self.meta.get("doc_id"):
            ET.SubElement(doc_info, _fb2_tag("id")).text = self.meta["doc_id"]

        if any(self.meta.get(k) for k in ("publisher", "city", "year", "isbn")):
            pub_info = ET.SubElement(desc, _fb2_tag("publish-info"))
            if self.meta.get("publisher"):
                ET.SubElement(pub_info, _fb2_tag("publisher")).text = self.meta["publisher"]
            if self.meta.get("city"):
                ET.SubElement(pub_info, _fb2_tag("city")).text = self.meta["city"]
            if self.meta.get("year"):
                ET.SubElement(pub_info, _fb2_tag("year")).text = self.meta["year"]
            if self.meta.get("isbn"):
                ET.SubElement(pub_info, _fb2_tag("isbn")).text = self.meta["isbn"]

        body_el = ET.SubElement(fb2, _fb2_tag("body"))
        if body_root is not None:
            skip_ids = self._collect_notebodies(body_root)
            has_direct_sections = any(
                _local_name(ch.tag) == "section" and id(ch) not in skip_ids for ch in body_root
            )
            if has_direct_sections:
                top_loose_sec: ET.Element | None = None
                for ch in body_root:
                    if id(ch) in skip_ids:
                        continue
                    ln = _local_name(ch.tag)
                    if ln in ("notes", "notebody"):
                        continue
                    if ln == "title" and len(body_el) == 0:
                        self._convert_title_el(body_el, ch)
                    elif ln == "epigraph" and not any(_local_name(c.tag) == "section" for c in body_el):
                        self._convert_epigraph(body_el, ch)
                    elif ln == "section":
                        top_loose_sec = None
                        sec = ET.SubElement(body_el, _fb2_tag("section"))
                        self._assign_element_id(sec, ch)
                        self._convert_blocks(sec, ch, skip_ids, allow_title=True, allow_sections=True)
                        if len(sec) == 0:
                            body_el.remove(sec)
                    else:
                        if top_loose_sec is None:
                            top_loose_sec = ET.SubElement(body_el, _fb2_tag("section"))
                        wrapper = ET.Element("wrapper")
                        wrapper.append(ch)
                        self._convert_blocks(top_loose_sec, wrapper, skip_ids, allow_title=False)
                        if len(top_loose_sec) == 0:
                            body_el.remove(top_loose_sec)
                            top_loose_sec = None
            else:
                sec = ET.SubElement(body_el, _fb2_tag("section"))
                self._convert_blocks(sec, body_root, skip_ids, allow_title=True, allow_sections=True)
                if len(sec) == 0:
                    body_el.remove(sec)

        if not any(_local_name(c.tag) == "section" for c in body_el):
            sec = ET.SubElement(body_el, _fb2_tag("section"))
            ET.SubElement(sec, _fb2_tag("p")).text = self.meta.get("title") or ""

        # Регистрируем оставшиеся неиспользованные notebodies, если в тексте не было ссылок
        for orig_id in self._raw_notebodies:
            self._ensure_note_registered(orig_id)

        if self._note_elements:
            notes_body = ET.SubElement(fb2, _fb2_tag("body"), {"name": "notes"})
            for fb2_id, fallback_title, nb_el in self._note_elements:
                nsec = ET.SubElement(notes_body, _fb2_tag("section"), {"id": fb2_id})
                has_nb_title = any(_local_name(c.tag) == "title" for c in nb_el)
                if not has_nb_title:
                    ntitle = ET.SubElement(nsec, _fb2_tag("title"))
                    ET.SubElement(ntitle, _fb2_tag("p")).text = fallback_title
                self._convert_blocks(nsec, nb_el, skip_ids=set(), allow_title=has_nb_title)
                if len(nsec) == 0 or (len(nsec) == 1 and _local_name(nsec[0].tag) == "title"):
                    whole = _clean_text("".join(nb_el.itertext()))
                    if whole:
                        ET.SubElement(nsec, _fb2_tag("p")).text = whole

        for a_el, raw_frag in self._pending_internal_links:
            resolved_id = self._id_map.get(raw_frag)
            if resolved_id:
                a_el.set(f"{{{XLINK_NS}}}href", f"#{resolved_id}")

        for bin_id, (mime, raw_bytes) in self.binaries.items():
            bin_el = ET.SubElement(fb2, _fb2_tag("binary"), {"id": bin_id, "content-type": mime})
            bin_el.text = base64.b64encode(raw_bytes).decode("ascii")

        return serialize_fb2_root(fb2)


def _convert_fb3_zip(zf: zipfile.ZipFile, source_name: str = "") -> bytes:
    validate_zip_entries_count(zf, max_entries=_MAX_ZIP_ENTRIES)
    budget = ZipReadBudget(
        max_total_bytes=_MAX_TOTAL_UNCOMPRESSED_BYTES,
        max_entry_bytes=_MAX_SINGLE_ENTRY_BYTES,
    )
    try:
        index = _build_zip_index(zf)
    except EpubError as exc:
        raise Fb3Error(str(exc)) from exc

    root_rels = _parse_opc_rels(zf, index, "_rels/.rels", "", budget=budget)
    _check_fb3_drm(zf, index, root_rels)

    desc_path = _find_description_path(index, root_rels)
    desc_rels = (
        _parse_opc_rels(zf, index, _rels_path_for_part(desc_path), desc_path, budget=budget)
        if desc_path
        else []
    )
    body_path, cover_path = _find_body_and_cover_paths(index, root_rels, desc_rels)

    if not desc_path and not body_path:
        raise Fb3Error("FB3 description.xml and body.xml not found in archive")

    meta: dict = {
        "title": "",
        "authors": [],
        "translators": [],
        "genres": ["unrecognised"],
        "lang": "ru",
        "src_lang": "",
        "annotation_paras": [],
        "sequences": [],
        "publisher": "",
        "city": "",
        "year": "",
        "isbn": "",
        "doc_id": "",
    }
    if desc_path:
        try:
            desc_raw = _read_zip_member(zf, index, desc_path, budget=budget)
            if desc_raw:
                desc_root = _safe_parse_xml(desc_raw)
                meta = _parse_fb3_description(desc_root)
        except EpubError as exc:
            raise Fb3Error(str(exc)) from exc

    if source_name and (not meta["title"] or not meta["authors"]):
        fb_authors, fb_title = _infer_author_title_from_filename(source_name)
        if not meta["title"]:
            meta["title"] = fb_title
        if not meta["authors"]:
            meta["authors"] = fb_authors

    body_rels = (
        _parse_opc_rels(zf, index, _rels_path_for_part(body_path), body_path, budget=budget)
        if body_path
        else []
    )

    body_root: ET.Element | None = None
    if body_path:
        try:
            body_raw = _read_zip_member(zf, index, body_path, budget=budget)
            if body_raw:
                body_root = _safe_parse_xml(body_raw)
        except EpubError as exc:
            raise Fb3Error(str(exc)) from exc

    builder = _Fb3ToFb2Builder(
        zf,
        index,
        meta,
        body_path,
        cover_path,
        body_rels,
        budget=budget,
    )
    return builder.build_fb2_bytes(body_root)


def fb3_bytes_to_fb2_bytes(fb3_bytes: bytes, source_name: str = "") -> bytes:
    """Конвертирует байты .fb3 (OPC ZIP) в байты FB2 2.1 XML."""
    if not fb3_bytes:
        raise Fb3Error("Empty FB3 data")
    try:
        with zipfile.ZipFile(io.BytesIO(fb3_bytes), "r") as zf:
            return _convert_fb3_zip(zf, source_name=source_name)
    except Fb3Error:
        raise
    except (zipfile.BadZipFile, ZipSecurityError, ET.ParseError) as exc:
        raise Fb3Error(f"Invalid FB3 archive: {exc}") from exc
    except Exception as exc:
        raise Fb3Error(f"Failed to parse FB3: {exc}") from exc


def fb3_file_to_fb2_bytes(filepath: str) -> bytes:
    """Конвертирует файл .fb3 с диска в байты FB2 2.1 XML."""
    if not filepath or not os.path.isfile(filepath):
        raise Fb3Error(f"FB3 file not found: {filepath}")
    try:
        with zipfile.ZipFile(filepath, "r") as zf:
            return _convert_fb3_zip(zf, source_name=filepath)
    except Fb3Error:
        raise
    except (zipfile.BadZipFile, ZipSecurityError, ET.ParseError) as exc:
        raise Fb3Error(f"Invalid FB3 archive: {exc}") from exc
    except Exception as exc:
        raise Fb3Error(f"Failed to parse FB3: {exc}") from exc


def _fb3_meta_to_standard_dict(raw_meta: dict) -> dict:
    """Преобразует внутренний словарь _parse_fb3_description в стандартный формат метаданных FBC GUI."""
    authors = list(raw_meta.get("authors") or [])
    first, mid, last = authors[0] if authors else ("", "", "")
    translators = list(raw_meta.get("translators") or [])
    tr_first, tr_mid, tr_last = translators[0] if translators else ("", "", "")
    sequences = list(raw_meta.get("sequences") or [])
    series, num = sequences[0] if sequences else ("", "")
    ann_paras = [p for p in (raw_meta.get("annotation_paras") or []) if p]
    return {
        "first": first,
        "last": last,
        "mid": mid,
        "series": series,
        "num": str(num or ""),
        "title": str(raw_meta.get("title") or ""),
        "genres": list(raw_meta.get("genres") or ["unrecognised"]),
        "lang": str(raw_meta.get("lang") or "ru"),
        "src_lang": str(raw_meta.get("src_lang") or ""),
        "date": str(raw_meta.get("date") or ""),
        "annotation": "\n\n".join(ann_paras),
        "annotation_has_rich_xml": False,
        "translator_last": tr_last,
        "translator_first": tr_first,
        "translator_middle": tr_mid,
        "extra_translators_count": max(0, len(translators) - 1),
        "publisher": str(raw_meta.get("publisher") or ""),
        "city": str(raw_meta.get("city") or ""),
        "year": str(raw_meta.get("year") or ""),
        "isbn": str(raw_meta.get("isbn") or ""),
    }


def _extract_fb3_meta_cover_from_zip(
    zf: zipfile.ZipFile,
    *,
    source_name: str = "",
    include_cover: bool = True,
) -> tuple[dict, bytes | None, str | None]:
    validate_zip_entries_count(zf, max_entries=_MAX_ZIP_ENTRIES)
    budget = ZipReadBudget(
        max_total_bytes=_MAX_TOTAL_UNCOMPRESSED_BYTES,
        max_entry_bytes=_MAX_SINGLE_ENTRY_BYTES,
    )
    try:
        index = _build_zip_index(zf)
    except EpubError as exc:
        raise Fb3Error(str(exc)) from exc

    root_rels = _parse_opc_rels(zf, index, "_rels/.rels", "", budget=budget)
    _check_fb3_drm(zf, index, root_rels)

    desc_path = _find_description_path(index, root_rels)
    desc_rels = (
        _parse_opc_rels(zf, index, _rels_path_for_part(desc_path), desc_path, budget=budget)
        if desc_path
        else []
    )
    _body_path, cover_path = _find_body_and_cover_paths(index, root_rels, desc_rels)
    if not desc_path and not _body_path:
        raise Fb3Error("FB3 description.xml and body.xml not found in archive")

    raw_meta: dict = {
        "title": "",
        "authors": [],
        "translators": [],
        "genres": ["unrecognised"],
        "lang": "ru",
        "src_lang": "",
        "date": "",
        "date_value": "",
        "annotation_paras": [],
        "sequences": [],
        "publisher": "",
        "city": "",
        "year": "",
        "isbn": "",
        "doc_id": "",
    }
    if desc_path:
        try:
            desc_raw = _read_zip_member(zf, index, desc_path, budget=budget)
            if desc_raw:
                raw_meta = _parse_fb3_description(_safe_parse_xml(desc_raw))
        except EpubError as exc:
            raise Fb3Error(str(exc)) from exc

    if source_name and (not raw_meta["title"] or not raw_meta["authors"]):
        fb_authors, fb_title = _infer_author_title_from_filename(source_name)
        if not raw_meta["title"]:
            raw_meta["title"] = fb_title
        if not raw_meta["authors"]:
            raw_meta["authors"] = fb_authors

    cover_bytes: bytes | None = None
    cover_mime: str | None = None
    if include_cover and cover_path:
        norm_cov = _norm_zip_path(cover_path)
        try:
            raw_cov = _read_zip_member(zf, index, norm_cov, budget=budget)
        except EpubError as exc:
            raise Fb3Error(str(exc)) from exc
        if raw_cov:
            ext = posixpath.splitext(norm_cov)[1].lower()
            mime = _IMAGE_MIMES.get(ext, "")
            if mime != "image/svg+xml":
                try:
                    cover_bytes, cover_mime = _convert_image_for_fb2(raw_cov, mime)
                except ValueError as exc:
                    raise Fb3Error(f"Unsafe cover image inside FB3 ({norm_cov}): {exc}") from exc

    return _fb3_meta_to_standard_dict(raw_meta), cover_bytes, cover_mime


def extract_fb3_metadata_and_cover(
    source: str | bytes,
    *,
    source_name: str = "",
    include_cover: bool = True,
) -> tuple[dict, bytes | None, str | None]:
    """Быстро извлекает метаданные и обложку из .fb3 (путь или байты), не читая и не разбирая body.xml."""
    if isinstance(source, (bytes, bytearray)):
        if not source:
            raise Fb3Error("Empty FB3 data")
        try:
            with zipfile.ZipFile(io.BytesIO(source), "r") as zf:
                return _extract_fb3_meta_cover_from_zip(
                    zf, source_name=source_name, include_cover=include_cover
                )
        except Fb3Error:
            raise
        except (zipfile.BadZipFile, ZipSecurityError, ET.ParseError) as exc:
            raise Fb3Error(f"Invalid FB3 archive: {exc}") from exc
        except Exception as exc:
            raise Fb3Error(f"Failed to read FB3 metadata: {exc}") from exc

    filepath = str(source or "")
    if not filepath or not os.path.isfile(filepath):
        raise Fb3Error(f"FB3 file not found: {filepath}")
    try:
        with zipfile.ZipFile(filepath, "r") as zf:
            return _extract_fb3_meta_cover_from_zip(
                zf, source_name=source_name or filepath, include_cover=include_cover
            )
    except Fb3Error:
        raise
    except (zipfile.BadZipFile, ZipSecurityError, ET.ParseError) as exc:
        raise Fb3Error(f"Invalid FB3 archive: {exc}") from exc
    except Exception as exc:
        raise Fb3Error(f"Failed to read FB3 metadata: {exc}") from exc
