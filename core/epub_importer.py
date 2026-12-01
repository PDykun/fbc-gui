"""Встроенный импортёр EPUB / EPUB 3 -> FB2 2.1 XML и обратная запись метаданных/обложки в OPF."""

from __future__ import annotations

import base64
import html
import html.entities
import io
import os
import posixpath
import re
import stat
import tempfile
import urllib.parse
import xml.etree.ElementTree as ET
import zipfile
from xml.parsers import expat as _xml_expat

from core.fb2.common import FB2_NS, HAS_PIL, XLINK_NS, Image, logger, normalize_isbn
from core.fb2_genres import normalize_genre_list
from core.fs_utils import atomic_replace
from core.zip_security import (
    DEFAULT_MAX_ENTRY_BYTES,
    DEFAULT_MAX_TOTAL_BYTES,
    DEFAULT_MAX_ZIP_ENTRIES,
    ZipReadBudget,
    ZipSecurityError,
    read_zip_entry_streaming,
)

# Ограничения безопасности при распаковке EPUB (защита от zip-бомб)
_MAX_ZIP_ENTRIES = DEFAULT_MAX_ZIP_ENTRIES
_MAX_SINGLE_ENTRY_BYTES = DEFAULT_MAX_ENTRY_BYTES
_MAX_TOTAL_UNCOMPRESSED_BYTES = DEFAULT_MAX_TOTAL_BYTES

_FONT_EXTS = (".ttf", ".otf", ".woff", ".woff2", ".eot")
_ALLOWED_FONT_OBFUSCATION_ALGORITHMS = frozenset(
    u.lower()
    for u in (
        "http://www.idpf.org/2008/embedding",
        "http://ns.adobe.com/pdf/enc#RC",
    )
)
_IMAGE_MIMES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".svg": "image/svg+xml",
    ".bmp": "image/bmp",
}
_EXT_BY_MIME = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/gif": ".gif",
    "image/webp": ".webp",
}

_DC_NS = "http://purl.org/dc/elements/1.1/"
_OPF_NS = "http://www.idpf.org/2007/opf"
_CONTAINER_NS = "urn:oasis:names:tc:opendocument:xmlns:container"
_EPUB_NS = "http://www.idpf.org/2007/ops"
_XML_NS = "http://www.w3.org/XML/1998/namespace"

_XML_ENCODING_RE = re.compile(rb'encoding\s*=\s*["\']([^"\']+)["\']', re.IGNORECASE)
_XML_DECL_ENC_TEXT_RE = re.compile(r'(<\?xml\b[^>]*?encoding\s*=\s*)(["\'])[^"\']+\2', re.IGNORECASE)
_ENTITY_DECL_TEXT_RE = re.compile(r"<!\s*ENTITY\b", re.IGNORECASE)
_DOCTYPE_INTERNAL_TEXT_RE = re.compile(r"<!DOCTYPE\b[^>]*\[", re.IGNORECASE | re.DOTALL)
_DOCTYPE_SIMPLE_TEXT_RE = re.compile(r"<!DOCTYPE\b[^>]*>", re.IGNORECASE | re.DOTALL)
_HTML_ENTITY_RE = re.compile(r"&([A-Za-z][A-Za-z0-9]+);")
_XML_STD_ENTITIES = frozenset({"amp", "lt", "gt", "quot", "apos"})
_XML_INVALID_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")
_WHITESPACE_RE = re.compile(r"\s+")
_SAFE_ID_RE = re.compile(r"[^A-Za-z0-9_.-]+")


class EpubError(RuntimeError):
    """Базовая ошибка разбора или сохранения EPUB."""


class EpubDrmError(EpubError):
    """Книга EPUB защищена DRM и не может быть импортирована."""


def _local_name(tag: str) -> str:
    if not isinstance(tag, str):
        return ""
    if "}" in tag:
        return tag.rsplit("}", 1)[1].lower()
    if ":" in tag:
        return tag.rsplit(":", 1)[1].lower()
    return tag.lower()


def _norm_zip_path(path: str) -> str:
    raw = urllib.parse.unquote(str(path or "")).replace("\\", "/")
    if "#" in raw:
        raw = raw.split("#", 1)[0]
    norm = posixpath.normpath(raw.lstrip("/"))
    if norm in ("", ".") or norm.startswith("../") or norm == "..":
        return ""
    return norm


def _resolve_zip_href(base_dir: str, href: str) -> tuple[str, str]:
    raw = str(href or "").strip()
    if not raw or raw.startswith(("http://", "https://", "mailto:", "data:")):
        return "", ""
    if "#" in raw:
        path_part, frag = raw.split("#", 1)
    else:
        path_part, frag = raw, ""
    path_part = urllib.parse.unquote(path_part).replace("\\", "/")
    if not path_part:
        return "", frag
    joined = posixpath.normpath(posixpath.join(base_dir, path_part)) if base_dir else posixpath.normpath(path_part)
    joined = joined.lstrip("/")
    if joined.startswith("../") or joined == "..":
        return "", frag
    return joined, frag


def _build_zip_index(zf: zipfile.ZipFile) -> dict[str, zipfile.ZipInfo]:
    infos = zf.infolist()
    if len(infos) > _MAX_ZIP_ENTRIES:
        raise EpubError("EPUB archive contains too many entries")
    total_size = 0
    index: dict[str, zipfile.ZipInfo] = {}
    for info in infos:
        if info.is_dir():
            continue
        if info.file_size > _MAX_SINGLE_ENTRY_BYTES:
            raise EpubError(f"EPUB entry exceeds size limit: {info.filename}")
        total_size += max(0, info.file_size)
        if total_size > _MAX_TOTAL_UNCOMPRESSED_BYTES:
            raise EpubError("EPUB archive exceeds uncompressed size limit")
        norm = _norm_zip_path(info.filename)
        if norm:
            index[norm] = info
            index.setdefault(norm.lower(), info)
    return index


def _read_zip_member(
    zf: zipfile.ZipFile,
    index: dict[str, zipfile.ZipInfo],
    path: str,
    *,
    budget: ZipReadBudget | None = None,
) -> bytes | None:
    norm = _norm_zip_path(path)
    if not norm:
        return None
    info = index.get(norm) or index.get(norm.lower())
    if info is None:
        return None
    try:
        return read_zip_entry_streaming(zf, info, max_bytes=_MAX_SINGLE_ENTRY_BYTES, budget=budget)
    except ZipSecurityError as exc:
        raise EpubError(str(exc)) from exc


def _replace_html_entities(text: str) -> str:
    def _sub(match: re.Match[str]) -> str:
        name = match.group(1)
        if name in _XML_STD_ENTITIES:
            return match.group(0)
        cp = html.entities.name2codepoint.get(name)
        if cp is not None:
            return f"&#{cp};"
        decoded = html.unescape(match.group(0))
        if decoded != match.group(0):
            return "".join(f"&#{ord(ch)};" for ch in decoded)
        return " "

    return _HTML_ENTITY_RE.sub(_sub, text)


class _UnsafeXmlPrologError(ValueError):
    pass


class _XmlPrologDone(Exception):
    pass


def _decode_xml_bytes(raw_bytes: bytes) -> str:
    """Декодирует XML-байты с учётом BOM (UTF-8/16/32) и объявления encoding="..."."""
    if raw_bytes.startswith((b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")):
        return raw_bytes.decode("utf-32", errors="replace")
    if raw_bytes.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw_bytes.decode("utf-16", errors="replace")
    if raw_bytes.startswith(b"\xef\xbb\xbf"):
        return raw_bytes[3:].decode("utf-8", errors="replace")
    if raw_bytes.startswith((b"<\x00\x00\x00", b"\x00\x00\x00<")):
        enc = "utf-32-le" if raw_bytes.startswith(b"<\x00\x00\x00") else "utf-32-be"
        return raw_bytes.decode(enc, errors="replace")
    if raw_bytes.startswith((b"<\x00", b"\x00<")):
        enc = "utf-16-le" if raw_bytes.startswith(b"<\x00") else "utf-16-be"
        return raw_bytes.decode(enc, errors="replace")

    encodings: list[str] = []
    m_enc = _XML_ENCODING_RE.search(raw_bytes[:256])
    if m_enc:
        declared = m_enc.group(1).decode("ascii", errors="ignore").strip()
        if declared:
            encodings.append(declared)
    for enc in ("utf-8", "utf-16", "windows-1251", "koi8-r", "latin1"):
        if enc not in [e.lower() for e in encodings]:
            encodings.append(enc)
    for enc in encodings:
        try:
            return raw_bytes.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
    return raw_bytes.decode("utf-8", errors="replace")


def _has_unsafe_xml_prolog(raw_bytes: bytes, decoded_text: str) -> bool:
    """Проверяет пролог XML через Expat и декодированный текст на наличие ENTITY или внутреннего подмножества DOCTYPE."""
    if _ENTITY_DECL_TEXT_RE.search(decoded_text) or _DOCTYPE_INTERNAL_TEXT_RE.search(decoded_text):
        return True

    def _reject_entity(*_args):
        raise _UnsafeXmlPrologError("ENTITY")

    def _check_doctype(_name, _sysid, _pubid, has_internal_subset):
        if has_internal_subset:
            raise _UnsafeXmlPrologError("DOCTYPE internal subset")

    def _stop_after_prolog(*_args):
        raise _XmlPrologDone()

    parser = _xml_expat.ParserCreate()
    parser.EntityDeclHandler = _reject_entity
    parser.StartDoctypeDeclHandler = _check_doctype
    parser.StartElementHandler = _stop_after_prolog
    chunk_size = 65536
    total_len = len(raw_bytes)
    try:
        for offset in range(0, total_len, chunk_size):
            end = offset + chunk_size
            parser.Parse(raw_bytes[offset:end], end >= total_len)
    except _XmlPrologDone:
        return False
    except _UnsafeXmlPrologError:
        return True
    except _xml_expat.ExpatError:
        return False
    return False


def _safe_parse_xml(raw_bytes: bytes, *, html_entities: bool = False) -> ET.Element:
    if not raw_bytes:
        raise EpubError("Empty XML document inside EPUB")
    text = _decode_xml_bytes(raw_bytes)
    if _has_unsafe_xml_prolog(raw_bytes, text):
        raise EpubError("Unsafe XML DOCTYPE/ENTITY declaration inside EPUB")
    cleaned = _DOCTYPE_SIMPLE_TEXT_RE.sub("", text)
    cleaned = _XML_DECL_ENC_TEXT_RE.sub(r"\1\2utf-8\2", cleaned, count=1)
    if html_entities:
        cleaned = _XML_INVALID_CHARS_RE.sub("", cleaned)
        cleaned = _replace_html_entities(cleaned)
    return ET.fromstring(cleaned.encode("utf-8"))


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


def _clean_text(text: str) -> str:
    if not text:
        return ""
    cleaned = _XML_INVALID_CHARS_RE.sub("", text)
    return _WHITESPACE_RE.sub(" ", cleaned).strip()


def _split_person_name(raw_name: str) -> tuple[str, str, str]:
    name = _clean_text(raw_name)
    if not name:
        return "", "", ""
    if "," in name:
        last_part, rest_part = [p.strip() for p in name.split(",", 1)]
        rest_tokens = rest_part.split()
        first = rest_tokens[0] if rest_tokens else ""
        mid = " ".join(rest_tokens[1:]) if len(rest_tokens) > 1 else ""
        return first, mid, last_part
    parts = name.split()
    if len(parts) == 1:
        return "", "", parts[0]
    if len(parts) == 2:
        return parts[0], "", parts[1]
    return parts[0], " ".join(parts[1:-1]), parts[-1]


def _normalize_lang(raw_lang: str) -> str:
    val = _clean_text(raw_lang).lower().replace("_", "-")
    if not val:
        return "ru"
    primary = val.split("-", 1)[0]
    return primary[:8] if primary else "ru"


def _strip_html_tags(raw: str) -> str:
    if not raw:
        return ""
    text = re.sub(r"<\s*br\s*/?\s*>", "\n", raw, flags=re.IGNORECASE)
    text = re.sub(r"</\s*(p|div|li|h[1-6])\s*>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text)
    lines = [_clean_text(line) for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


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


def _fb2_tag(name: str) -> str:
    return f"{{{FB2_NS}}}{name}"


def _convert_image_for_fb2(raw_bytes: bytes, mime: str) -> tuple[bytes, str]:
    """Приводит WebP/BMP/GIF к PNG/JPEG с проверкой лимита пикселей (защита от decompression bomb)."""
    low_mime = (mime or "").lower()
    if low_mime in ("image/jpeg", "image/jpg"):
        return raw_bytes, "image/jpeg"
    if low_mime == "image/png":
        return raw_bytes, "image/png"
    if HAS_PIL and Image is not None and low_mime in ("image/webp", "image/bmp", "image/gif", ""):
        from core.fb2.xml_io import MAX_COVER_IMAGE_PIXELS
        from core.image_optimizer import open_raster_image_safely

        img = None
        try:
            img = open_raster_image_safely(raw_bytes, max_pixels=MAX_COVER_IMAGE_PIXELS, load=True)
            if img is not None:
                out = io.BytesIO()
                if img.mode in ("RGBA", "LA", "P"):
                    img.convert("RGBA").save(out, format="PNG")
                    return out.getvalue(), "image/png"
                img.convert("RGB").save(out, format="JPEG", quality=92)
                return out.getvalue(), "image/jpeg"
        except ValueError:
            raise
        except Exception as exc:
            decompression_bomb_err = getattr(Image, "DecompressionBombError", ())
            if decompression_bomb_err and isinstance(exc, decompression_bomb_err):
                raise ValueError(str(exc)) from exc
            logger.debug("Не удалось сконвертировать изображение (%s): %s", low_mime or "unknown", exc)
        finally:
            if img is not None:
                img.close()
    return raw_bytes, low_mime or "image/jpeg"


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
                src = child.attrib.get("src") or child.attrib.get(f"{{{XLINK_NS}}}href") or child.attrib.get("href") or ""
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
                src = child.attrib.get("src") or child.attrib.get(f"{{{XLINK_NS}}}href") or child.attrib.get("href") or ""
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
                    in ("p", "div", "section", "article", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "table", "blockquote", "figure", "pre")
                    for k in child
                )
                if has_block_kids:
                    if self._convert_blocks(parent_sec, child, doc_path, doc_dir, skip_ids, allow_title=allow_title and not has_title):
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
            rest = href[len("#__pending__"):]
            if "#" in rest:
                doc_p, frag = rest.split("#", 1)
                note_id = self._note_ref_map.get((doc_p, frag))
                if note_id:
                    a_el.attrib[href_attr] = f"#{note_id}"
                    continue
            a_el.attrib.pop(href_attr, None)
            a_el.attrib.pop("type", None)

    def build_fb2_bytes(self, toc_titles: dict[str, str]) -> bytes:
        ET.register_namespace("", FB2_NS)
        ET.register_namespace("l", XLINK_NS)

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
                                src = img_el.attrib.get("src") or img_el.attrib.get(f"{{{XLINK_NS}}}href") or img_el.attrib.get("href") or ""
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

        return ET.tostring(fb2, encoding="utf-8", xml_declaration=True)


def detect_epub_format_badge(filepath: str) -> str:
    """Возвращает короткий бейдж версии EPUB ('EPUB3' или 'EPUB') по атрибуту version в OPF."""
    if not filepath or not os.path.isfile(filepath):
        return "EPUB"
    try:
        with zipfile.ZipFile(filepath, "r") as zf:
            budget = ZipReadBudget(
                max_total_bytes=_MAX_TOTAL_UNCOMPRESSED_BYTES,
                max_entry_bytes=_MAX_SINGLE_ENTRY_BYTES,
            )
            index = _build_zip_index(zf)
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


def _join_person_name(first: str, mid: str, last: str) -> str:
    return " ".join(p.strip() for p in (first, mid, last) if p and p.strip())


def _unique_manifest_id(manifest_el: ET.Element, base_id: str) -> str:
    existing = {item.attrib.get("id", "") for item in manifest_el if _local_name(item.tag) == "item"}
    if base_id not in existing:
        return base_id
    idx = 2
    while f"{base_id}-{idx}" in existing:
        idx += 1
    return f"{base_id}-{idx}"


def _update_opf_metadata_and_cover(
    opf_root: ET.Element,
    opf_dir: str,
    meta: dict,
    *,
    cover_bytes: bytes | None = None,
    cover_mime: str = "image/jpeg",
    cover_modified: bool = False,
    orig_meta: dict | None = None,
) -> tuple[bytes, dict[str, bytes], set[str]]:
    """Обновляет XML OPF, возвращает (opf_bytes, replacements_by_zip_path, removed_zip_paths)."""
    ET.register_namespace("", _OPF_NS)
    ET.register_namespace("dc", _DC_NS)
    ET.register_namespace("opf", _OPF_NS)

    root_ns = opf_root.tag[1:].split("}", 1)[0] if opf_root.tag.startswith("{") else ""
    opf_q = (lambda t: f"{{{root_ns}}}{t}") if root_ns else (lambda t: t)
    dc_q = lambda t: f"{{{_DC_NS}}}{t}"
    is_epub3 = str(opf_root.attrib.get("version", "2.0")).strip().startswith("3")

    metadata_el = next((c for c in opf_root if _local_name(c.tag) == "metadata"), None)
    if metadata_el is None:
        metadata_el = ET.Element(opf_q("metadata"))
        opf_root.insert(0, metadata_el)
    manifest_el = next((c for c in opf_root if _local_name(c.tag) == "manifest"), None)

    refines_map: dict[str, dict[str, str]] = {}
    for ch in metadata_el:
        if _local_name(ch.tag) == "meta":
            ref = ch.attrib.get("refines", "").strip()
            prop = ch.attrib.get("property", "").strip().lower()
            if ref.startswith("#") and prop:
                refines_map.setdefault(ref[1:], {})[prop] = _clean_text("".join(ch.itertext()))

    # 1. Название
    title_val = (meta.get("title") or "").strip()
    title_el = next((c for c in metadata_el if _local_name(c.tag) == "title"), None)
    if title_el is not None:
        title_el.text = title_val
    elif title_val:
        ET.SubElement(metadata_el, dc_q("title")).text = title_val

    # 2. Автор
    author_str = _join_person_name(meta.get("first", ""), meta.get("mid", ""), meta.get("last", ""))
    author_el = None
    for ch in metadata_el:
        if _local_name(ch.tag) == "creator":
            role = _get_opf_role(ch, refines_map)
            if role not in ("trl", "translator"):
                author_el = ch
                break
    if author_el is not None:
        author_el.text = author_str
    elif author_str:
        ET.SubElement(metadata_el, dc_q("creator")).text = author_str

    # 3. Язык
    if "lang" in meta:
        lang_val = _normalize_lang(meta.get("lang", ""))
        lang_el = next((c for c in metadata_el if _local_name(c.tag) == "language"), None)
        if lang_el is not None:
            lang_el.text = lang_val
        elif lang_val:
            ET.SubElement(metadata_el, dc_q("language")).text = lang_val

    # 4. Издательство
    if "publisher" in meta:
        pub_val = (meta.get("publisher") or "").strip()
        pub_el = next((c for c in metadata_el if _local_name(c.tag) == "publisher"), None)
        if pub_val:
            if pub_el is None:
                pub_el = ET.SubElement(metadata_el, dc_q("publisher"))
            pub_el.text = pub_val
        elif pub_el is not None:
            metadata_el.remove(pub_el)

    # 5. ISBN
    if "isbn" in meta:
        isbn_val = (meta.get("isbn") or "").strip()
        isbn_el = None
        for ch in metadata_el:
            if _local_name(ch.tag) != "identifier":
                continue
            scheme = next((v.strip().lower() for k, v in ch.attrib.items() if _local_name(k) == "scheme"), "")
            txt = (ch.text or "").strip().lower()
            if scheme == "isbn" or "isbn" in txt:
                isbn_el = ch
                break
        if isbn_val:
            if isbn_el is None:
                isbn_el = ET.SubElement(metadata_el, dc_q("identifier"))
                if not is_epub3:
                    isbn_el.set(f"{{{_OPF_NS}}}scheme", "ISBN")
            isbn_el.text = isbn_val
        elif isbn_el is not None:
            metadata_el.remove(isbn_el)

    # 6. Аннотация
    if "annotation" in meta:
        anno_val = (meta.get("annotation") or "").strip()
        desc_el = next((c for c in metadata_el if _local_name(c.tag) == "description"), None)
        if anno_val:
            if desc_el is None:
                desc_el = ET.SubElement(metadata_el, dc_q("description"))
            desc_el.text = anno_val
        elif desc_el is not None:
            metadata_el.remove(desc_el)

    # 7. Жанры (dc:subject)
    if "genres" in meta:
        new_genres = normalize_genre_list(meta.get("genres"))
        old_genres = normalize_genre_list((orig_meta or {}).get("genres")) if isinstance(orig_meta, dict) else None
        if old_genres is None or new_genres != old_genres:
            for ch in list(metadata_el):
                if _local_name(ch.tag) == "subject":
                    metadata_el.remove(ch)
            for code in new_genres:
                ET.SubElement(metadata_el, dc_q("subject")).text = code

    # 8. Переводчик
    tr_keys = ("translator_first", "translator_middle", "translator_last")
    if any(k in meta for k in tr_keys):
        tr_str = _join_person_name(
            meta.get("translator_first", ""),
            meta.get("translator_middle", ""),
            meta.get("translator_last", ""),
        )
        tr_el = None
        for ch in metadata_el:
            if _local_name(ch.tag) in ("creator", "contributor"):
                if _get_opf_role(ch, refines_map) in ("trl", "translator"):
                    tr_el = ch
                    break
        if tr_str:
            if tr_el is not None:
                tr_el.text = tr_str
            else:
                tr_el = ET.SubElement(metadata_el, dc_q("contributor"))
                tr_el.text = tr_str
                if is_epub3:
                    tr_id = "fbc-translator"
                    tr_el.set("id", tr_id)
                    m_role = ET.SubElement(
                        metadata_el,
                        opf_q("meta"),
                        {"refines": f"#{tr_id}", "property": "role", "scheme": "marc:relators"},
                    )
                    m_role.text = "trl"
                else:
                    tr_el.set(f"{{{_OPF_NS}}}role", "trl")
        elif tr_el is not None:
            tr_id = tr_el.attrib.get("id", "").strip()
            metadata_el.remove(tr_el)
            if tr_id:
                for ch in list(metadata_el):
                    if _local_name(ch.tag) == "meta" and ch.attrib.get("refines", "").strip() == f"#{tr_id}":
                        metadata_el.remove(ch)

    # 9. Серия и номер в серии (calibre:series + EPUB 3 belongs-to-collection)
    if "series" in meta or "num" in meta:
        series_val = (meta.get("series") or "").strip()
        num_val = (meta.get("num") or "").strip()
        removed_col_ids: set[str] = set()
        for ch in list(metadata_el):
            if _local_name(ch.tag) != "meta":
                continue
            mname = ch.attrib.get("name", "").strip().lower()
            mprop = ch.attrib.get("property", "").strip().lower()
            if mname in ("calibre:series", "calibre:series_index"):
                metadata_el.remove(ch)
            elif mprop == "belongs-to-collection":
                cid = ch.attrib.get("id", "").strip()
                if cid:
                    removed_col_ids.add(cid)
                metadata_el.remove(ch)
        if removed_col_ids:
            for ch in list(metadata_el):
                if _local_name(ch.tag) == "meta":
                    ref = ch.attrib.get("refines", "").strip()
                    if ref.startswith("#") and ref[1:] in removed_col_ids:
                        metadata_el.remove(ch)
        if series_val:
            ET.SubElement(metadata_el, opf_q("meta"), {"name": "calibre:series", "content": series_val})
            if num_val:
                ET.SubElement(metadata_el, opf_q("meta"), {"name": "calibre:series_index", "content": num_val})
            if is_epub3:
                col_id = "fbc-collection"
                c_el = ET.SubElement(metadata_el, opf_q("meta"), {"property": "belongs-to-collection", "id": col_id})
                c_el.text = series_val
                t_el = ET.SubElement(metadata_el, opf_q("meta"), {"refines": f"#{col_id}", "property": "collection-type"})
                t_el.text = "series"
                if num_val:
                    p_el = ET.SubElement(metadata_el, opf_q("meta"), {"refines": f"#{col_id}", "property": "group-position"})
                    p_el.text = num_val

    # 10. Обложка
    replacements: dict[str, bytes] = {}
    removed_paths: set[str] = set()
    if cover_modified and cover_bytes and manifest_el is not None:
        norm_mime = (cover_mime or "image/jpeg").strip().lower()
        if norm_mime == "image/jpg":
            norm_mime = "image/jpeg"
        ext = _EXT_BY_MIME.get(norm_mime, ".jpg")

        cover_item = None
        for item in manifest_el:
            if _local_name(item.tag) == "item" and "cover-image" in item.attrib.get("properties", "").split():
                cover_item = item
                break
        if cover_item is None:
            meta_cover_id = ""
            for ch in metadata_el:
                if _local_name(ch.tag) == "meta" and ch.attrib.get("name", "").strip().lower() == "cover":
                    meta_cover_id = ch.attrib.get("content", "").strip()
                    break
            if meta_cover_id:
                for item in manifest_el:
                    if _local_name(item.tag) == "item" and item.attrib.get("id", "").strip() == meta_cover_id:
                        cover_item = item
                        break

        if cover_item is not None:
            old_href = cover_item.attrib.get("href", "").strip()
            old_zip_path, _ = _resolve_zip_href(opf_dir, old_href)
            old_ext = posixpath.splitext(old_href)[1].lower()
            if old_zip_path and old_ext == ext:
                replacements[old_zip_path] = cover_bytes
                cover_item.set("media-type", norm_mime)
            else:
                base_href = posixpath.splitext(old_href or "cover")[0] + ext
                new_zip_path, _ = _resolve_zip_href(opf_dir, base_href)
                if not new_zip_path:
                    base_href = f"cover{ext}"
                    new_zip_path = posixpath.join(opf_dir, base_href) if opf_dir else base_href
                cover_item.set("href", base_href)
                cover_item.set("media-type", norm_mime)
                replacements[new_zip_path] = cover_bytes
                if old_zip_path and old_zip_path != new_zip_path:
                    removed_paths.add(old_zip_path)
        else:
            new_href = f"cover{ext}"
            new_zip_path = posixpath.join(opf_dir, new_href) if opf_dir else new_href
            new_id = _unique_manifest_id(manifest_el, "fbc-cover-image")
            attrib = {"id": new_id, "href": new_href, "media-type": norm_mime}
            if is_epub3:
                attrib["properties"] = "cover-image"
            ET.SubElement(manifest_el, opf_q("item"), attrib)
            ET.SubElement(metadata_el, opf_q("meta"), {"name": "cover", "content": new_id})
            replacements[new_zip_path] = cover_bytes

    opf_out = ET.tostring(opf_root, encoding="utf-8", xml_declaration=True)
    return opf_out, replacements, removed_paths


def save_epub_metadata_to_source(
    epub_path: str,
    meta: dict,
    *,
    cover_bytes: bytes | None = None,
    cover_mime: str = "image/jpeg",
    cover_modified: bool = False,
    orig_meta: dict | None = None,
) -> str:
    """Атомарно обновляет метаданные OPF и обложку внутри .epub (с mimetype первым и ZIP_STORED)."""
    if not epub_path or not os.path.isfile(epub_path):
        raise FileNotFoundError(f"EPUB file not found: {epub_path}")

    orig_mode = None
    if os.name != "nt":
        try:
            orig_mode = stat.S_IMODE(os.stat(epub_path).st_mode)
        except OSError:
            orig_mode = 0o644

    parent_dir = os.path.dirname(os.path.abspath(epub_path)) or "."
    fd, tmp_epub = tempfile.mkstemp(prefix=".fbc_save_", suffix=".epub", dir=parent_dir)
    os.close(fd)

    try:
        with zipfile.ZipFile(epub_path, "r") as zin:
            budget = ZipReadBudget(
                max_total_bytes=_MAX_TOTAL_UNCOMPRESSED_BYTES,
                max_entry_bytes=_MAX_SINGLE_ENTRY_BYTES,
            )
            index = _build_zip_index(zin)
            _check_epub_drm(zin, index, budget=budget)
            opf_path = _find_opf_path(zin, index, budget=budget)
            opf_bytes = _read_zip_member(zin, index, opf_path, budget=budget)
            if not opf_bytes:
                raise EpubError(f"OPF not found in EPUB: {opf_path}")
            opf_root = _safe_parse_xml(opf_bytes)
            opf_dir = posixpath.dirname(opf_path)

            new_opf_bytes, replacements, removed_paths = _update_opf_metadata_and_cover(
                opf_root,
                opf_dir,
                meta,
                cover_bytes=cover_bytes,
                cover_mime=cover_mime,
                cover_modified=cover_modified,
                orig_meta=orig_meta,
            )
            replacements[_norm_zip_path(opf_path)] = new_opf_bytes

            mimetype_bytes = _read_zip_member(zin, index, "mimetype", budget=budget) or b"application/epub+zip"
            written_paths: set[str] = set()

            with zipfile.ZipFile(tmp_epub, "w") as zout:
                # Стандарт EPUB OCF: mimetype обязан идти первым и без сжатия (ZIP_STORED)
                mt_info = zipfile.ZipInfo("mimetype")
                mt_info.compress_type = zipfile.ZIP_STORED
                zout.writestr(mt_info, mimetype_bytes, compress_type=zipfile.ZIP_STORED)
                written_paths.add("mimetype")

                for info in zin.infolist():
                    norm_name = _norm_zip_path(info.filename)
                    if not norm_name or norm_name == "mimetype":
                        continue
                    if norm_name in removed_paths:
                        continue
                    if norm_name in replacements:
                        zout.writestr(info.filename, replacements[norm_name], compress_type=zipfile.ZIP_DEFLATED)
                    else:
                        try:
                            raw_entry = read_zip_entry_streaming(
                                zin, info, max_bytes=_MAX_SINGLE_ENTRY_BYTES, budget=budget
                            )
                        except ZipSecurityError as exc:
                            raise EpubError(str(exc)) from exc
                        zout.writestr(info, raw_entry)
                    written_paths.add(norm_name)

                for new_path, new_data in replacements.items():
                    if new_path not in written_paths:
                        zout.writestr(new_path, new_data, compress_type=zipfile.ZIP_DEFLATED)
                        written_paths.add(new_path)

        with zipfile.ZipFile(tmp_epub, "r") as zchk:
            bad_member = zchk.testzip()
            if bad_member is not None:
                raise EpubError(f"EPUB integrity check failed ({bad_member})")

        if orig_mode is not None:
            try:
                os.chmod(tmp_epub, orig_mode)
            except OSError:
                pass
        atomic_replace(tmp_epub, epub_path)
        logger.info("Метаданные/обложка сохранены в исходный EPUB: %s", epub_path)
        return epub_path
    except Exception:
        if os.path.exists(tmp_epub):
            os.remove(tmp_epub)
        raise




