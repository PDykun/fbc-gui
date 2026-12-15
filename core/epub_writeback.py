"""Обратная запись метаданных и обложки в исходный EPUB (обновление OPF и атомарная перепаковка)."""

from __future__ import annotations

import os
import posixpath
import stat
import tempfile
import xml.etree.ElementTree as ET
import zipfile

from core.epub_opf import _check_epub_drm, _find_opf_path, _get_opf_role
from core.epub_xml_utils import (
    _DC_NS,
    _EXT_BY_MIME,
    _OPF_NS,
    EpubError,
    _clean_text,
    _effective_build_zip_index,
    _effective_zip_limits,
    _join_person_name,
    _local_name,
    _norm_zip_path,
    _normalize_lang,
    _read_zip_member,
    _resolve_zip_href,
    _safe_parse_xml,
)
from core.fb2.common import logger
from core.fb2.xml_io import serialize_xml_with_namespaces
from core.fb2_genres import normalize_genre_list
from core.fs_utils import atomic_replace, prepare_windows_io_path
from core.zip_security import ZipReadBudget, ZipSecurityError, read_zip_entry_streaming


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
                t_el = ET.SubElement(
                    metadata_el, opf_q("meta"), {"refines": f"#{col_id}", "property": "collection-type"}
                )
                t_el.text = "series"
                if num_val:
                    p_el = ET.SubElement(
                        metadata_el, opf_q("meta"), {"refines": f"#{col_id}", "property": "group-position"}
                    )
                    p_el.text = num_val

    # 10. Обложка
    replacements: dict[str, bytes] = {}
    removed_paths: set[str] = set()
    if cover_modified and not cover_bytes:
        raise ValueError("cover_bytes is required when cover_modified=True")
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

    opf_out = serialize_xml_with_namespaces(opf_root, extra_ns={"dc": _DC_NS, "opf": _OPF_NS})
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
    if not epub_path:
        raise FileNotFoundError(f"EPUB file not found: {epub_path}")
    if cover_modified and not cover_bytes:
        raise ValueError("cover_bytes is required when cover_modified=True")
    src_io = prepare_windows_io_path(epub_path)
    if not os.path.isfile(src_io):
        raise FileNotFoundError(f"EPUB file not found: {epub_path}")

    orig_mode = None
    if os.name != "nt":
        try:
            orig_mode = stat.S_IMODE(os.stat(src_io).st_mode)
        except OSError:
            orig_mode = 0o644

    parent_dir = os.path.dirname(os.path.abspath(epub_path)) or "."
    fd, tmp_epub = tempfile.mkstemp(prefix=".fbc_save_", suffix=".epub", dir=prepare_windows_io_path(parent_dir))
    os.close(fd)
    tmp_io = prepare_windows_io_path(tmp_epub)

    try:
        _, max_single, max_total = _effective_zip_limits()
        with zipfile.ZipFile(src_io, "r") as zin:
            budget = ZipReadBudget(
                max_total_bytes=max_total,
                max_entry_bytes=max_single,
            )
            index = _effective_build_zip_index(zin)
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
            replacements_by_low: dict[str, tuple[str, bytes]] = {
                _norm_zip_path(k).lower(): (_norm_zip_path(k), v)
                for k, v in replacements.items()
                if _norm_zip_path(k)
            }
            removed_low: set[str] = {
                _norm_zip_path(p).lower() for p in removed_paths if _norm_zip_path(p)
            }

            mimetype_bytes = _read_zip_member(zin, index, "mimetype", budget=budget) or b"application/epub+zip"
            written_low: set[str] = set()

            repack_budget = ZipReadBudget(
                max_total_bytes=max_total,
                max_entry_bytes=max_single,
            )
            with zipfile.ZipFile(tmp_io, "w") as zout:
                # Стандарт EPUB OCF: mimetype обязан идти первым и без сжатия (ZIP_STORED)
                mt_info = zipfile.ZipInfo("mimetype")
                mt_info.compress_type = zipfile.ZIP_STORED
                zout.writestr(mt_info, mimetype_bytes, compress_type=zipfile.ZIP_STORED)
                written_low.add("mimetype")

                for info in zin.infolist():
                    norm_name = _norm_zip_path(info.filename)
                    norm_low = norm_name.lower()
                    if not norm_name or norm_low == "mimetype":
                        continue
                    if norm_low in removed_low:
                        continue
                    if norm_low in replacements_by_low:
                        if norm_low in written_low:
                            continue
                        zout.writestr(info.filename, replacements_by_low[norm_low][1], compress_type=zipfile.ZIP_DEFLATED)
                    else:
                        try:
                            raw_entry = read_zip_entry_streaming(zin, info, max_bytes=max_single, budget=repack_budget)
                        except ZipSecurityError as exc:
                            raise EpubError(str(exc)) from exc
                        zout.writestr(info, raw_entry)
                    written_low.add(norm_low)

                for low_key, (new_path, new_data) in replacements_by_low.items():
                    if low_key not in written_low:
                        zout.writestr(new_path, new_data, compress_type=zipfile.ZIP_DEFLATED)
                        written_low.add(low_key)

        with zipfile.ZipFile(tmp_io, "r") as zchk:
            bad_member = zchk.testzip()
            if bad_member is not None:
                raise EpubError(f"EPUB integrity check failed ({bad_member})")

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
        logger.info("Метаданные/обложка сохранены в исходный EPUB: %s", epub_path)
        return epub_path
    except Exception:
        if os.path.exists(tmp_io):
            try:
                os.remove(tmp_io)
            except OSError:
                pass
        raise
