"""Разбор контейнера EPUB: проверка DRM, поиск и парсинг OPF, оглавления NAV/NCX и бейдж версии."""

from __future__ import annotations

import os
import posixpath
import re
import xml.etree.ElementTree as ET
import zipfile

from core.epub_xml_utils import (
    _ALLOWED_FONT_OBFUSCATION_ALGORITHMS,
    _FONT_EXTS,
    EpubDrmError,
    EpubError,
    _clean_text,
    _effective_build_zip_index,
    _effective_zip_limits,
    _local_name,
    _norm_zip_path,
    _normalize_lang,
    _read_zip_member,
    _resolve_zip_href,
    _safe_parse_xml,
    _split_person_name,
    _strip_html_tags,
)
from core.fb2.common import logger, normalize_isbn
from core.fb2_genres import normalize_genre_list
from core.zip_security import ZipReadBudget


def _check_epub_drm(
    zf: zipfile.ZipFile,
    index: dict[str, zipfile.ZipInfo],
    *,
    budget: ZipReadBudget | None = None,
) -> None:
    if _read_zip_member(zf, index, "META-INF/rights.xml", budget=budget) is not None:
        raise EpubDrmError("EPUB is protected with DRM (META-INF/rights.xml)")
    enc_bytes = _read_zip_member(zf, index, "META-INF/encryption.xml", budget=budget)
    if not enc_bytes:
        return
    try:
        root = _safe_parse_xml(enc_bytes)
    except Exception as exc:
        raise EpubDrmError("EPUB contains unreadable encryption metadata") from exc
    for elem in root.iter():
        if _local_name(elem.tag) != "encrypteddata":
            continue
        uris: list[str] = []
        algorithm = ""
        for child in elem.iter():
            lname = _local_name(child.tag)
            if lname == "cipherreference":
                uri = child.attrib.get("URI") or child.attrib.get("uri") or ""
                if uri:
                    uris.append(uri.lower())
            elif lname == "encryptionmethod" and not algorithm:
                algorithm = (child.attrib.get("Algorithm") or child.attrib.get("algorithm") or "").strip().lower()
        if not uris:
            raise EpubDrmError("EPUB content is protected with DRM")
        for uri in uris:
            clean_uri = uri.split("#", 1)[0].split("?", 1)[0]
            if not clean_uri.endswith(_FONT_EXTS):
                raise EpubDrmError(f"EPUB content is protected with DRM ({uri})")
            if algorithm not in _ALLOWED_FONT_OBFUSCATION_ALGORITHMS:
                raise EpubDrmError(
                    f"EPUB font uses unsupported encryption algorithm ({algorithm or 'missing'})"
                )


def _find_opf_path(
    zf: zipfile.ZipFile,
    index: dict[str, zipfile.ZipInfo],
    *,
    budget: ZipReadBudget | None = None,
) -> str:
    cont_bytes = _read_zip_member(zf, index, "META-INF/container.xml", budget=budget)
    if cont_bytes:
        root = _safe_parse_xml(cont_bytes)
        for elem in root.iter():
            if _local_name(elem.tag) == "rootfile":
                full_path = elem.attrib.get("full-path", "").strip()
                if full_path:
                    norm = _norm_zip_path(full_path)
                    if norm:
                        return norm
    for path in index:
        if path.lower().endswith(".opf"):
            return path
    raise EpubError("OPF package document not found in EPUB")


def _get_opf_role(elem: ET.Element, refines_map: dict[str, dict[str, str]]) -> str:
    for attr_name, attr_val in elem.attrib.items():
        if _local_name(attr_name) == "role":
            return attr_val.strip().lower()
    elem_id = elem.attrib.get("id", "").strip()
    if elem_id and elem_id in refines_map:
        return refines_map[elem_id].get("role", "").strip().lower()
    return ""


def _parse_opf_package(
    zf: zipfile.ZipFile,
    index: dict[str, zipfile.ZipInfo],
    opf_path: str,
    *,
    budget: ZipReadBudget | None = None,
) -> dict:
    opf_bytes = _read_zip_member(zf, index, opf_path, budget=budget)
    if not opf_bytes:
        raise EpubError(f"OPF file not found in archive: {opf_path}")
    root = _safe_parse_xml(opf_bytes)
    opf_dir = posixpath.dirname(opf_path)

    metadata_el = None
    manifest_el = None
    spine_el = None
    for child in root:
        lname = _local_name(child.tag)
        if lname == "metadata":
            metadata_el = child
        elif lname == "manifest":
            manifest_el = child
        elif lname == "spine":
            spine_el = child

    manifest: dict[str, dict] = {}
    nav_path = ""
    ncx_path = ""
    cover_item_id = ""
    if manifest_el is not None:
        for item in manifest_el:
            if _local_name(item.tag) != "item":
                continue
            item_id = item.attrib.get("id", "").strip()
            href = item.attrib.get("href", "").strip()
            media_type = item.attrib.get("media-type", "").strip().lower()
            props = set(item.attrib.get("properties", "").split())
            resolved, _ = _resolve_zip_href(opf_dir, href)
            if not item_id or not resolved:
                continue
            manifest[item_id] = {
                "id": item_id,
                "href": href,
                "path": resolved,
                "media_type": media_type,
                "properties": props,
            }
            if "nav" in props and not nav_path:
                nav_path = resolved
            if "cover-image" in props and not cover_item_id:
                cover_item_id = item_id
            if media_type == "application/x-dtbncx+xml" and not ncx_path:
                ncx_path = resolved

    spine_paths: list[str] = []
    toc_id = ""
    if spine_el is not None:
        toc_id = spine_el.attrib.get("toc", "").strip()
        for itemref in spine_el:
            if _local_name(itemref.tag) != "itemref":
                continue
            if itemref.attrib.get("linear", "yes").strip().lower() == "no":
                continue
            idref = itemref.attrib.get("idref", "").strip()
            if idref in manifest:
                spine_paths.append(manifest[idref]["path"])
    if toc_id and toc_id in manifest and not ncx_path:
        ncx_path = manifest[toc_id]["path"]

    refines_map: dict[str, dict[str, str]] = {}
    meta_cover_ref = ""
    series_name = ""
    series_num = ""
    collection_ids: list[tuple[str, str]] = []
    if metadata_el is not None:
        for child in metadata_el:
            if _local_name(child.tag) != "meta":
                continue
            refines = child.attrib.get("refines", "").strip()
            prop = child.attrib.get("property", "").strip().lower()
            text_val = _clean_text("".join(child.itertext()))
            if refines.startswith("#") and prop:
                ref_id = refines[1:]
                refines_map.setdefault(ref_id, {})[prop] = text_val
            if prop == "belongs-to-collection" and text_val:
                collection_ids.append((child.attrib.get("id", "").strip(), text_val))
            mname = child.attrib.get("name", "").strip().lower()
            mcontent = child.attrib.get("content", "").strip()
            if mname == "cover" and mcontent:
                meta_cover_ref = mcontent
            elif mname == "calibre:series" and mcontent and not series_name:
                series_name = _clean_text(mcontent)
            elif mname == "calibre:series_index" and mcontent and not series_num:
                series_num = _clean_text(mcontent)

    if collection_ids:
        chosen_id, chosen_name = collection_ids[0]
        for cid, cname in collection_ids:
            ctype = refines_map.get(cid, {}).get("collection-type", "").lower()
            if ctype == "series":
                chosen_id, chosen_name = cid, cname
                break
        series_name = chosen_name
        pos = refines_map.get(chosen_id, {}).get("group-position", "")
        if pos:
            series_num = pos

    if series_num:
        m_int = re.match(r"^(\d+)(?:\.0+)?$", series_num)
        if m_int:
            series_num = m_int.group(1)

    title = ""
    authors: list[tuple[str, str, str]] = []
    translators: list[tuple[str, str, str]] = []
    lang = ""
    publisher = ""
    isbn = ""
    annotation = ""
    raw_subjects: list[str] = []

    if metadata_el is not None:
        for child in metadata_el:
            lname = _local_name(child.tag)
            text_val = _clean_text("".join(child.itertext()))
            if not text_val:
                continue
            if lname == "title" and not title:
                title = text_val
            elif lname == "creator":
                role = _get_opf_role(child, refines_map)
                person = _split_person_name(text_val)
                if role in ("trl", "translator"):
                    translators.append(person)
                else:
                    authors.append(person)
            elif lname == "contributor":
                role = _get_opf_role(child, refines_map)
                if role in ("trl", "translator"):
                    translators.append(_split_person_name(text_val))
            elif lname == "language" and not lang:
                lang = _normalize_lang(text_val)
            elif lname == "publisher" and not publisher:
                publisher = text_val
            elif lname == "identifier":
                scheme = ""
                for k, v in child.attrib.items():
                    if _local_name(k) == "scheme":
                        scheme = v.strip().lower()
                low_val = text_val.lower()
                cleaned_id = re.sub(r"^(?:urn:)?isbn\s*[:\s]*", "", text_val, flags=re.IGNORECASE).strip()
                if scheme == "isbn" or "isbn" in low_val:
                    cand = normalize_isbn(cleaned_id)
                    if cand:
                        isbn = cand
                elif not isbn:
                    cand = normalize_isbn(cleaned_id)
                    if len(re.sub(r"[^0-9Xx]", "", cand)) in (10, 13):
                        isbn = cand
            elif lname == "description" and not annotation:
                annotation = _strip_html_tags("".join(child.itertext()))
            elif lname == "subject":
                raw_subjects.append(text_val)

    cover_path = ""
    cover_mime = ""
    if cover_item_id and cover_item_id in manifest:
        cover_path = manifest[cover_item_id]["path"]
        cover_mime = manifest[cover_item_id]["media_type"]
    elif meta_cover_ref:
        if meta_cover_ref in manifest:
            cover_path = manifest[meta_cover_ref]["path"]
            cover_mime = manifest[meta_cover_ref]["media_type"]
        else:
            for item in manifest.values():
                if item["href"] == meta_cover_ref or posixpath.basename(item["path"]) == meta_cover_ref:
                    cover_path = item["path"]
                    cover_mime = item["media_type"]
                    break
    if not cover_path:
        for item in manifest.values():
            if item["media_type"].startswith("image/") and "cover" in item["path"].lower():
                cover_path = item["path"]
                cover_mime = item["media_type"]
                break

    return {
        "opf_path": opf_path,
        "opf_dir": opf_dir,
        "manifest": manifest,
        "spine_paths": spine_paths,
        "nav_path": nav_path,
        "ncx_path": ncx_path,
        "cover_path": cover_path,
        "cover_mime": cover_mime,
        "title": title,
        "authors": authors,
        "translators": translators,
        "lang": lang or "ru",
        "publisher": publisher,
        "isbn": isbn,
        "annotation": annotation,
        "genres": normalize_genre_list(raw_subjects),
        "series": series_name,
        "series_num": series_num,
    }


def _parse_toc_titles(
    zf: zipfile.ZipFile,
    index: dict[str, zipfile.ZipInfo],
    pkg: dict,
    *,
    budget: ZipReadBudget | None = None,
) -> dict[str, str]:
    """Возвращает карту path -> заголовок главы из EPUB 3 nav.xhtml или EPUB 2 toc.ncx."""
    titles: dict[str, str] = {}
    nav_path = pkg.get("nav_path", "")
    if nav_path:
        raw = _read_zip_member(zf, index, nav_path, budget=budget)
        if raw:
            try:
                root = _safe_parse_xml(raw, html_entities=True)
                nav_dir = posixpath.dirname(nav_path)
                for nav in root.iter():
                    if _local_name(nav.tag) != "nav":
                        continue
                    epub_type = ""
                    for k, v in nav.attrib.items():
                        if _local_name(k) == "type":
                            epub_type = v.strip().lower()
                    if epub_type and "toc" not in epub_type.split():
                        continue
                    for a_el in nav.iter():
                        if _local_name(a_el.tag) != "a":
                            continue
                        href = a_el.attrib.get("href", "").strip()
                        label = _clean_text("".join(a_el.itertext()))
                        if not href or not label:
                            continue
                        resolved, _ = _resolve_zip_href(nav_dir, href)
                        if resolved and resolved not in titles:
                            titles[resolved] = label
            except Exception as e:
                logger.debug("Не удалось разобрать nav.xhtml: %s", e)

    ncx_path = pkg.get("ncx_path", "")
    if not titles and ncx_path:
        raw = _read_zip_member(zf, index, ncx_path, budget=budget)
        if raw:
            try:
                root = _safe_parse_xml(raw, html_entities=True)
                ncx_dir = posixpath.dirname(ncx_path)
                for np_el in root.iter():
                    if _local_name(np_el.tag) != "navpoint":
                        continue
                    label = ""
                    src = ""
                    for ch in np_el:
                        ln = _local_name(ch.tag)
                        if ln == "navlabel":
                            label = _clean_text("".join(ch.itertext()))
                        elif ln == "content":
                            src = ch.attrib.get("src", "").strip()
                    if label and src:
                        resolved, _ = _resolve_zip_href(ncx_dir, src)
                        if resolved and resolved not in titles:
                            titles[resolved] = label
            except Exception as e:
                logger.debug("Не удалось разобрать toc.ncx: %s", e)
    return titles


def detect_epub_format_badge(filepath: str) -> str:
    """Возвращает короткий бейдж версии EPUB ('EPUB3' или 'EPUB') по атрибуту version в OPF."""
    if not filepath or not os.path.isfile(filepath):
        return "EPUB"
    try:
        _, max_single, max_total = _effective_zip_limits()
        with zipfile.ZipFile(filepath, "r") as zf:
            budget = ZipReadBudget(
                max_total_bytes=max_total,
                max_entry_bytes=max_single,
            )
            index = _effective_build_zip_index(zf)
            opf_path = _find_opf_path(zf, index, budget=budget)
            opf_bytes = _read_zip_member(zf, index, opf_path, budget=budget)
            if not opf_bytes:
                return "EPUB"
            root = _safe_parse_xml(opf_bytes)
            ver = str(root.attrib.get("version", "")).strip()
            if ver.startswith("3"):
                return "EPUB3"
    except Exception:
        pass
    return "EPUB"
