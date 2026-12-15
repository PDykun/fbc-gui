"""Обратная запись метаданных и обложки в исходный .fb3 (обновление description.xml, .rels и атомарная перепаковка)."""

from __future__ import annotations

import os
import posixpath
import stat
import tempfile
import xml.etree.ElementTree as ET
import zipfile

from core.epub_xml_utils import (
    _EXT_BY_MIME,
    _MAX_SINGLE_ENTRY_BYTES,
    _MAX_TOTAL_UNCOMPRESSED_BYTES,
    _MAX_ZIP_ENTRIES,
    EpubError,
    _build_zip_index,
    _join_person_name,
    _local_name,
    _norm_zip_path,
    _normalize_lang,
    _read_zip_member,
    _safe_parse_xml,
)
from core.fb2.common import logger
from core.fb2.xml_io import serialize_xml_with_namespaces
from core.fb2_genres import normalize_genre_list
from core.fb3_importer import (
    Fb3Error,
    _check_fb3_drm,
    _find_description_path,
    _parse_opc_rels,
    _rels_path_for_part,
)
from core.fs_utils import atomic_replace, prepare_windows_io_path
from core.zip_security import (
    ZipReadBudget,
    ZipSecurityError,
    read_zip_entry_streaming,
    validate_zip_entries_count,
)

_FB3_DESC_NS = "http://www.fictionbook.org/FictionBook3/description"
_OPC_RELS_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
_OPC_CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
_THUMBNAIL_REL_TYPE = "http://schemas.openxmlformats.org/package/2006/relationships/metadata/thumbnail"


def _make_qname_fn(root: ET.Element):
    root_ns = root.tag[1:].split("}", 1)[0] if isinstance(root.tag, str) and root.tag.startswith("{") else ""
    return root_ns, ((lambda t: f"{{{root_ns}}}{t}") if root_ns else (lambda t: t))


def _find_child_local(parent: ET.Element, local: str) -> ET.Element | None:
    for ch in parent:
        if _local_name(ch.tag) == local:
            return ch
    return None


def _update_subject_person(subject_el: ET.Element, q, first: str, mid: str, last: str) -> None:
    for tag_name, val in (("first-name", first), ("middle-name", mid), ("last-name", last)):
        el = _find_child_local(subject_el, tag_name)
        if val:
            if el is None:
                el = ET.SubElement(subject_el, q(tag_name))
            el.text = val
        elif el is not None:
            subject_el.remove(el)

    title_el = _find_child_local(subject_el, "title")
    if title_el is not None:
        full_name = _join_person_name(first, mid, last)
        main_el = _find_child_local(title_el, "main")
        if full_name:
            if main_el is None:
                main_el = ET.SubElement(title_el, q("main"))
            main_el.text = full_name
        else:
            subject_el.remove(title_el)


def _unique_subject_id(relations_el: ET.Element, base_id: str) -> str:
    existing = {
        (ch.attrib.get("id") or "").strip()
        for ch in relations_el
        if _local_name(ch.tag) == "subject"
    }
    if base_id not in existing:
        return base_id
    idx = 2
    while f"{base_id}-{idx}" in existing:
        idx += 1
    return f"{base_id}-{idx}"


def _update_fb3_description_xml(
    desc_root: ET.Element,
    meta: dict,
    *,
    orig_meta: dict | None = None,
) -> bytes:
    """Минимально патчит дерево <fb3-description>, сохраняя исходные namespace и неизвестные теги."""
    root_ns, q = _make_qname_fn(desc_root)
    has_orig = isinstance(orig_meta, dict)

    # 1. Название
    if "title" in meta:
        title_val = (meta.get("title") or "").strip()
        old_title = (orig_meta.get("title") or "").strip() if has_orig else None
        if old_title is None or title_val != old_title:
            title_el = _find_child_local(desc_root, "title")
            if title_val:
                if title_el is None:
                    title_el = ET.Element(q("title"))
                    desc_root.insert(0, title_el)
                main_el = _find_child_local(title_el, "main")
                if main_el is None:
                    main_el = ET.Element(q("main"))
                    title_el.insert(0, main_el)
                main_el.text = title_val
                for sub_el in list(title_el):
                    if _local_name(sub_el.tag) == "sub":
                        title_el.remove(sub_el)
            elif title_el is not None:
                main_el = _find_child_local(title_el, "main")
                if main_el is not None:
                    main_el.text = ""

    # 2. Автор
    author_keys = ("first", "mid", "last")
    if any(k in meta for k in author_keys):
        new_author = tuple((meta.get(k) or "").strip() for k in author_keys)
        old_author = tuple((orig_meta.get(k) or "").strip() for k in author_keys) if has_orig else None
        if old_author is None or new_author != old_author:
            rel_el = _find_child_local(desc_root, "fb3-relations")
            author_subj = None
            if rel_el is not None:
                for ch in rel_el:
                    if _local_name(ch.tag) == "subject" and (ch.attrib.get("link") or "").strip().lower() in (
                        "author",
                        "coauthor",
                    ):
                        author_subj = ch
                        break
            if any(new_author):
                if rel_el is None:
                    rel_el = ET.SubElement(desc_root, q("fb3-relations"))
                if author_subj is None:
                    author_subj = ET.SubElement(
                        rel_el,
                        q("subject"),
                        {"id": _unique_subject_id(rel_el, "fbc-author"), "link": "author"},
                    )
                _update_subject_person(author_subj, q, *new_author)
            elif author_subj is not None and rel_el is not None:
                rel_el.remove(author_subj)

    # 3. Переводчик
    tr_keys = ("translator_first", "translator_middle", "translator_last")
    if any(k in meta for k in tr_keys):
        new_tr = tuple((meta.get(k) or "").strip() for k in tr_keys)
        old_tr = tuple((orig_meta.get(k) or "").strip() for k in tr_keys) if has_orig else None
        if old_tr is None or new_tr != old_tr:
            rel_el = _find_child_local(desc_root, "fb3-relations")
            tr_subj = None
            if rel_el is not None:
                for ch in rel_el:
                    if _local_name(ch.tag) == "subject" and (ch.attrib.get("link") or "").strip().lower() == "translator":
                        tr_subj = ch
                        break
            if any(new_tr):
                if rel_el is None:
                    rel_el = ET.SubElement(desc_root, q("fb3-relations"))
                if tr_subj is None:
                    tr_subj = ET.SubElement(
                        rel_el,
                        q("subject"),
                        {"id": _unique_subject_id(rel_el, "fbc-translator"), "link": "translator"},
                    )
                _update_subject_person(tr_subj, q, *new_tr)
            elif tr_subj is not None and rel_el is not None:
                rel_el.remove(tr_subj)

    # 4. Жанры (<fb3-classification>/<subject>)
    if "genres" in meta:
        new_genres = normalize_genre_list(meta.get("genres"))
        old_genres = normalize_genre_list(orig_meta.get("genres")) if has_orig else None
        if old_genres is None or new_genres != old_genres:
            cls_el = _find_child_local(desc_root, "fb3-classification")
            if new_genres:
                if cls_el is None:
                    cls_el = ET.SubElement(desc_root, q("fb3-classification"))
                for ch in list(cls_el):
                    if _local_name(ch.tag) == "subject":
                        cls_el.remove(ch)
                for code in new_genres:
                    ET.SubElement(cls_el, q("subject")).text = code
            elif cls_el is not None:
                for ch in list(cls_el):
                    if _local_name(ch.tag) == "subject":
                        cls_el.remove(ch)
                if len(cls_el) == 0:
                    desc_root.remove(cls_el)

    # 5. Язык
    if "lang" in meta:
        lang_val = _normalize_lang(meta.get("lang", ""))
        old_lang = _normalize_lang(orig_meta.get("lang", "")) if has_orig else None
        if old_lang is None or lang_val != old_lang:
            lang_el = _find_child_local(desc_root, "lang")
            if lang_val:
                if lang_el is None:
                    lang_el = ET.SubElement(desc_root, q("lang"))
                lang_el.text = lang_val
            elif lang_el is not None:
                desc_root.remove(lang_el)

    # 6. Серия и номер в серии
    if "series" in meta or "num" in meta:
        series_val = (meta.get("series") or "").strip()
        num_val = (meta.get("num") or "").strip()
        old_series = (orig_meta.get("series") or "").strip() if has_orig else None
        old_num = (orig_meta.get("num") or "").strip() if has_orig else None
        if (old_series is None or series_val != old_series) or (old_num is None or num_val != old_num):
            seq_els = [ch for ch in desc_root if _local_name(ch.tag) == "sequence"]
            if series_val:
                if seq_els:
                    seq_el = seq_els[0]
                    for nested in list(seq_el):
                        if _local_name(nested.tag) == "sequence":
                            seq_el.remove(nested)
                    for extra in seq_els[1:]:
                        desc_root.remove(extra)
                else:
                    seq_el = ET.SubElement(desc_root, q("sequence"))
                seq_el.set("name", series_val)
                if num_val:
                    seq_el.set("number", num_val)
                else:
                    seq_el.attrib.pop("number", None)
            else:
                for seq_el in seq_els:
                    desc_root.remove(seq_el)

    # 7. Аннотация
    if "annotation" in meta:
        new_anno = (meta.get("annotation") or "").replace("\r\n", "\n").replace("\r", "\n").strip()
        old_anno = (
            (orig_meta.get("annotation") or "").replace("\r\n", "\n").replace("\r", "\n").strip()
            if has_orig
            else None
        )
        if old_anno is None or new_anno != old_anno:
            old_anno_el = _find_child_local(desc_root, "annotation")
            if old_anno_el is not None:
                desc_root.remove(old_anno_el)
            if new_anno:
                anno_el = ET.SubElement(desc_root, q("annotation"))
                for blk in new_anno.split("\n\n"):
                    lines = [ln.strip() for ln in blk.split("\n") if ln.strip()]
                    for ln in lines:
                        ET.SubElement(anno_el, q("p")).text = ln

    # 8. Издательство и ISBN (<paper-publish-info>)
    for field_name in ("publisher", "isbn"):
        if field_name not in meta:
            continue
        new_val = (meta.get(field_name) or "").strip()
        old_val = (orig_meta.get(field_name) or "").strip() if has_orig else None
        if old_val is not None and new_val == old_val:
            continue
        pub_el = _find_child_local(desc_root, "paper-publish-info")
        if new_val:
            if pub_el is None:
                pub_el = ET.SubElement(desc_root, q("paper-publish-info"))
            f_el = _find_child_local(pub_el, field_name)
            if f_el is None:
                f_el = ET.SubElement(pub_el, q(field_name))
            f_el.text = new_val
        elif pub_el is not None:
            f_el = _find_child_local(pub_el, field_name)
            if f_el is not None:
                pub_el.remove(f_el)
            if len(pub_el) == 0:
                desc_root.remove(pub_el)

    return serialize_xml_with_namespaces(desc_root, default_ns=root_ns or None)


def _ensure_content_type_extension(
    zf: zipfile.ZipFile,
    index: dict[str, zipfile.ZipInfo],
    ext_with_dot: str,
    mime: str,
    *,
    budget: ZipReadBudget | None = None,
) -> bytes | None:
    """Добавляет <Default Extension=... ContentType=.../> в [Content_Types].xml, если расширения там ещё нет."""
    ct_raw = _read_zip_member(zf, index, "[Content_Types].xml", budget=budget)
    if not ct_raw:
        return None
    try:
        ct_root = _safe_parse_xml(ct_raw)
    except Exception:
        return None

    ext_clean = ext_with_dot.lstrip(".").lower()
    if not ext_clean:
        return None

    for ch in ct_root:
        if _local_name(ch.tag) == "default":
            if (ch.attrib.get("Extension") or "").strip().lower() == ext_clean:
                return None

    ct_ns, q = _make_qname_fn(ct_root)
    ET.SubElement(ct_root, q("Default"), {"Extension": ext_clean, "ContentType": mime})
    return serialize_xml_with_namespaces(ct_root, default_ns=ct_ns or _OPC_CT_NS)


def _relative_opc_target(owner_part_path: str, target_zip_path: str) -> str:
    owner_dir = posixpath.dirname(_norm_zip_path(owner_part_path))
    norm_target = _norm_zip_path(target_zip_path)
    if not owner_dir:
        return norm_target
    return posixpath.relpath(norm_target, owner_dir)


def _update_or_add_cover_in_rels(
    zf: zipfile.ZipFile,
    index: dict[str, zipfile.ZipInfo],
    rels_path: str,
    owner_part_path: str,
    new_target_zip_path: str,
    *,
    existing_rel_id: str = "",
    budget: ZipReadBudget | None = None,
) -> bytes:
    """Обновляет Target существующей связи обложки или добавляет новую в OPC .rels."""
    rels_raw = _read_zip_member(zf, index, rels_path, budget=budget)
    if rels_raw:
        try:
            rels_root = _safe_parse_xml(rels_raw)
        except EpubError as exc:
            raise Fb3Error(str(exc)) from exc
    else:
        rels_root = ET.Element(f"{{{_OPC_RELS_NS}}}Relationships")

    rels_ns, q = _make_qname_fn(rels_root)
    rel_target = _relative_opc_target(owner_part_path, new_target_zip_path)

    if existing_rel_id:
        for ch in rels_root:
            if _local_name(ch.tag) == "relationship":
                rid = (ch.attrib.get("Id") or ch.attrib.get("id") or "").strip()
                if rid == existing_rel_id:
                    ch.set("Target", rel_target)
                    return serialize_xml_with_namespaces(rels_root, default_ns=rels_ns or _OPC_RELS_NS)

    existing_ids = {
        (ch.attrib.get("Id") or ch.attrib.get("id") or "").strip()
        for ch in rels_root
        if _local_name(ch.tag) == "relationship"
    }
    new_id = "fbcCover"
    idx = 2
    while new_id in existing_ids:
        new_id = f"fbcCover{idx}"
        idx += 1

    ET.SubElement(
        rels_root,
        q("Relationship"),
        {
            "Id": new_id,
            "Type": _THUMBNAIL_REL_TYPE,
            "Target": rel_target,
        },
    )
    return serialize_xml_with_namespaces(rels_root, default_ns=rels_ns or _OPC_RELS_NS)


def _prepare_fb3_cover_updates(
    zf: zipfile.ZipFile,
    index: dict[str, zipfile.ZipInfo],
    desc_path: str,
    root_rels: list[dict[str, str]],
    desc_rels: list[dict[str, str]],
    cover_bytes: bytes,
    cover_mime: str,
    *,
    budget: ZipReadBudget | None = None,
) -> tuple[dict[str, bytes], set[str]]:
    """Подготавливает замены и удаления для обновления или добавления обложки в FB3 OPC ZIP."""
    norm_mime = (cover_mime or "image/jpeg").strip().lower()
    if norm_mime == "image/jpg":
        norm_mime = "image/jpeg"
    ext = _EXT_BY_MIME.get(norm_mime, ".jpg")

    replacements: dict[str, bytes] = {}
    removed_paths: set[str] = set()

    desc_rels_path = _rels_path_for_part(desc_path) if desc_path else ""
    cover_rel = None
    cover_rels_path = ""
    cover_owner_path = ""

    for rels_list, rpath, owner_p in (
        (desc_rels, desc_rels_path, desc_path),
        (root_rels, "_rels/.rels", ""),
    ):
        if not rpath:
            continue
        for rel in rels_list:
            rtype = rel.get("type", "")
            resolved = rel.get("resolved", "")
            if resolved and (rtype.endswith("/thumbnail") or rtype.endswith("/cover")):
                cover_rel = rel
                cover_rels_path = rpath
                cover_owner_path = owner_p
                break
        if cover_rel is not None:
            break

    if cover_rel is not None:
        old_zip_path = _norm_zip_path(cover_rel["resolved"])
        old_ext = posixpath.splitext(old_zip_path)[1].lower()
        if old_zip_path and old_ext == ext:
            replacements[old_zip_path] = cover_bytes
            return replacements, removed_paths

        new_zip_path = posixpath.splitext(old_zip_path)[0] + ext if old_zip_path else f"fb3/img/cover{ext}"
        replacements[new_zip_path] = cover_bytes
        if old_zip_path and old_zip_path != new_zip_path:
            removed_paths.add(old_zip_path)
        replacements[cover_rels_path] = _update_or_add_cover_in_rels(
            zf,
            index,
            cover_rels_path,
            cover_owner_path,
            new_zip_path,
            existing_rel_id=cover_rel.get("id", ""),
            budget=budget,
        )
    else:
        desc_dir = posixpath.dirname(_norm_zip_path(desc_path)) if desc_path else "fb3"
        new_zip_path = posixpath.join(desc_dir, f"cover{ext}") if desc_dir else f"cover{ext}"
        replacements[new_zip_path] = cover_bytes
        replacements["_rels/.rels"] = _update_or_add_cover_in_rels(
            zf,
            index,
            "_rels/.rels",
            "",
            new_zip_path,
            budget=budget,
        )

    ct_updated = _ensure_content_type_extension(zf, index, ext, norm_mime, budget=budget)
    if ct_updated is not None:
        replacements["[Content_Types].xml"] = ct_updated

    return replacements, removed_paths


def save_fb3_metadata_to_source(
    fb3_path: str,
    meta: dict,
    *,
    cover_bytes: bytes | None = None,
    cover_mime: str = "image/jpeg",
    cover_modified: bool = False,
    orig_meta: dict | None = None,
) -> str:
    """Атомарно обновляет метаданные (description.xml) и обложку внутри исходного .fb3."""
    if not fb3_path:
        raise FileNotFoundError(f"FB3 file not found: {fb3_path}")
    if cover_modified and not cover_bytes:
        raise ValueError("cover_bytes is required when cover_modified=True")
    src_io = prepare_windows_io_path(fb3_path)
    if not os.path.isfile(src_io):
        raise FileNotFoundError(f"FB3 file not found: {fb3_path}")

    orig_mode = None
    if os.name != "nt":
        try:
            orig_mode = stat.S_IMODE(os.stat(src_io).st_mode)
        except OSError:
            orig_mode = 0o644

    parent_dir = os.path.dirname(os.path.abspath(fb3_path)) or "."
    fd, tmp_fb3 = tempfile.mkstemp(prefix=".fbc_save_", suffix=".fb3", dir=prepare_windows_io_path(parent_dir))
    os.close(fd)
    tmp_io = prepare_windows_io_path(tmp_fb3)

    try:
        with zipfile.ZipFile(src_io, "r") as zin:
            validate_zip_entries_count(zin, max_entries=_MAX_ZIP_ENTRIES)
            budget = ZipReadBudget(
                max_total_bytes=_MAX_TOTAL_UNCOMPRESSED_BYTES,
                max_entry_bytes=_MAX_SINGLE_ENTRY_BYTES,
            )
            try:
                index = _build_zip_index(zin)
            except EpubError as exc:
                raise Fb3Error(str(exc)) from exc

            root_rels = _parse_opc_rels(zin, index, "_rels/.rels", "", budget=budget)
            _check_fb3_drm(zin, index, root_rels)

            desc_path = _find_description_path(index, root_rels)
            if not desc_path:
                raise Fb3Error("FB3 description.xml not found in archive")

            try:
                desc_raw = _read_zip_member(zin, index, desc_path, budget=budget)
                if not desc_raw:
                    raise Fb3Error(f"FB3 description.xml is empty: {desc_path}")
                desc_root = _safe_parse_xml(desc_raw)
            except EpubError as exc:
                raise Fb3Error(str(exc)) from exc

            new_desc_bytes = _update_fb3_description_xml(desc_root, meta, orig_meta=orig_meta)
            replacements: dict[str, bytes] = {_norm_zip_path(desc_path): new_desc_bytes}
            removed_paths: set[str] = set()

            if cover_modified and cover_bytes:
                desc_rels = _parse_opc_rels(zin, index, _rels_path_for_part(desc_path), desc_path, budget=budget)
                cov_repl, cov_rem = _prepare_fb3_cover_updates(
                    zin,
                    index,
                    desc_path,
                    root_rels,
                    desc_rels,
                    cover_bytes,
                    cover_mime,
                    budget=budget,
                )
                replacements.update(cov_repl)
                removed_paths.update(cov_rem)

            replacements_low = {k.lower(): (k, v) for k, v in replacements.items()}
            removed_low = {p.lower() for p in removed_paths}
            written_low: set[str] = set()

            repack_budget = ZipReadBudget(
                max_total_bytes=_MAX_TOTAL_UNCOMPRESSED_BYTES,
                max_entry_bytes=_MAX_SINGLE_ENTRY_BYTES,
            )
            with zipfile.ZipFile(tmp_io, "w") as zout:
                for info in zin.infolist():
                    norm_name = _norm_zip_path(info.filename)
                    if not norm_name:
                        continue
                    norm_low = norm_name.lower()
                    if norm_low in removed_low:
                        continue
                    if norm_low in replacements_low:
                        _, new_data = replacements_low[norm_low]
                        zout.writestr(info.filename, new_data, compress_type=zipfile.ZIP_DEFLATED)
                    else:
                        try:
                            raw_entry = read_zip_entry_streaming(
                                zin,
                                info,
                                max_bytes=_MAX_SINGLE_ENTRY_BYTES,
                                budget=repack_budget,
                            )
                        except ZipSecurityError as exc:
                            raise Fb3Error(str(exc)) from exc
                        zout.writestr(info, raw_entry)
                    written_low.add(norm_low)

                for norm_low, (orig_key, new_data) in replacements_low.items():
                    if norm_low not in written_low:
                        zout.writestr(orig_key, new_data, compress_type=zipfile.ZIP_DEFLATED)
                        written_low.add(norm_low)

        with zipfile.ZipFile(tmp_io, "r") as zchk:
            bad_member = zchk.testzip()
            if bad_member is not None:
                raise Fb3Error(f"FB3 integrity check failed ({bad_member})")

        try:
            with open(tmp_io, "r+b") as sync_fh:
                sync_fh.flush()
                os.fsync(sync_fh.fileno())
        except OSError:
            pass

        if orig_mode is not None:
            try:
                os.chmod(tmp_io, orig_mode)
            except OSError:
                pass
        atomic_replace(tmp_io, src_io)
        logger.info("Метаданные/обложка сохранены в исходный FB3: %s", fb3_path)
        return fb3_path
    except Fb3Error:
        if os.path.exists(tmp_io):
            try:
                os.remove(tmp_io)
            except OSError:
                pass
        raise
    except (EpubError, ZipSecurityError, zipfile.BadZipFile, ET.ParseError) as exc:
        if os.path.exists(tmp_io):
            try:
                os.remove(tmp_io)
            except OSError:
                pass
        raise Fb3Error(str(exc)) from exc
    except Exception:
        if os.path.exists(tmp_io):
            try:
                os.remove(tmp_io)
            except OSError:
                pass
        raise
