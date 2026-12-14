"""OPC/ZIP разбор, проверка DRM и быстрое извлечение метаданных/обложки для FictionBook 3 (.fb3)."""

from __future__ import annotations

import io
import os
import posixpath
import sys
import urllib.parse
import xml.etree.ElementTree as ET
import zipfile

from core.doc_common import _infer_author_title_from_filename
from core.epub_xml_utils import (
    _IMAGE_MIMES,
    _MAX_SINGLE_ENTRY_BYTES,
    _MAX_TOTAL_UNCOMPRESSED_BYTES,
    _MAX_ZIP_ENTRIES,
    _SAFE_ID_RE,
    EpubError,
    _build_zip_index,
    _clean_text,
    _convert_image_for_fb2,
    _local_name,
    _norm_zip_path,
    _normalize_lang,
    _read_zip_member,
    _safe_parse_xml,
    _split_person_name,
)
from core.fb2.common import logger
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


def _fb3_attr(name: str, default):
    """Разрешает лимиты через фасад core.fb3_importer для совместимости с патчами в тестах."""
    mod = sys.modules.get("core.fb3_importer")
    return getattr(mod, name, default) if mod is not None else default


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
        max_total_bytes=_fb3_attr("_MAX_TOTAL_UNCOMPRESSED_BYTES", _MAX_TOTAL_UNCOMPRESSED_BYTES),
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
