"""Импорт, чтение и атомарная запись метаданных ComicInfo.xml для комиксов CBZ/CBR (без зависимостей от PyQt6)."""

from __future__ import annotations

import os
import re
import shutil
import stat
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Mapping, Sequence
from typing import Any

from core.fb2.common import HAS_LXML, LXML_ET
from core.fb2.metadata import _empty_meta, parse_library_author_name
from core.fb2.xml_io import (
    _BARE_AMP_RE,
    _decode_fb2_text,
    _has_disallowed_xml_declarations,
    serialize_xml_with_namespaces,
)
from core.fb2_genres import normalize_genre_list
from core.fs_utils import atomic_replace
from core.image_optimizer import MAX_OPTIMIZE_IMAGE_PIXELS, open_raster_image_safely
from core.logger import get_logger
from core.zip_security import (
    ZipReadBudget,
    read_zip_entry_streaming,
    validate_zip_entries_count,
)

logger = get_logger("comic_importer")

COMIC_EXTENSIONS = (".cbz", ".cbr", ".pdf")
COMIC_IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp")
MAX_COMIC_XML_BYTES = 2 * 1024 * 1024
MAX_COMIC_COVER_BYTES = 32 * 1024 * 1024
MAX_COMIC_ARCHIVE_TOTAL_BYTES = 1024 * 1024 * 1024  # 1 ГБ для многостраничных CBZ

_NATURAL_CHUNK_RE = re.compile(r"(\d+)")

_EXT_TO_MIME = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".bmp": "image/bmp",
}

_MIME_TO_EXT = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/bmp": ".bmp",
}


def is_comic_path(filepath: str | None) -> bool:
    """Возвращает True, если путь относится к поддерживаемому формату комиксов (.cbz / .cbr / .pdf)."""
    return str(filepath or "").strip().lower().endswith(COMIC_EXTENSIONS)


def is_comic_book_data(data: Mapping[str, Any] | None) -> bool:
    """Возвращает True, если запись книги в очереди является комиксом (.cbz / .cbr / комикс .pdf)."""
    if not isinstance(data, Mapping):
        return False
    if "is_comic" in data:
        return bool(data.get("is_comic"))
    if str(data.get("source_format") or "").strip().upper() in ("CBZ", "CBR", "PDF"):
        return True
    return is_comic_path(data.get("path"))


def _natural_sort_key(name: str) -> list[tuple[int, int | str]]:
    """Ключ натуральной сортировки имён страниц (page_2.jpg перед page_10.jpg)."""
    norm = str(name or "").replace("\\", "/").lower()
    parts = _NATURAL_CHUNK_RE.split(norm)
    key: list[tuple[int, int | str]] = []
    for part in parts:
        if not part:
            continue
        if part.isdigit():
            key.append((0, int(part)))
        else:
            key.append((1, part))
    return key


def _is_safe_zip_member(filename: str) -> bool:
    norm = str(filename or "").replace("\\", "/")
    if not norm or norm.startswith("/"):
        return False
    parts = [p for p in norm.split("/") if p]
    if not parts or ".." in parts:
        return False
    if "__MACOSX" in parts or parts[-1].startswith("._"):
        return False
    return True


def _guess_image_mime(filename: str) -> str:
    ext = os.path.splitext(str(filename or ""))[1].lower()
    return _EXT_TO_MIME.get(ext, "image/jpeg")


def _local_tag(el: ET.Element) -> str:
    tag = el.tag if isinstance(el.tag, str) else ""
    return tag.rsplit("}", 1)[-1]


def _find_child_ci(root: ET.Element, name: str) -> ET.Element | None:
    low = name.lower()
    for child in root:
        if _local_tag(child).lower() == low:
            return child
    return None


def _child_text_ci(root: ET.Element, name: str) -> str:
    el = _find_child_ci(root, name)
    if el is None or not el.text:
        return ""
    return el.text.strip()


_COMIC_XML_DECL_ENC_RE = re.compile(r'(<\?xml\b[^>]*?encoding\s*=\s*)(["\'])[^"\']+\2', re.IGNORECASE)


def _parse_comic_xml_root(xml_bytes: bytes | None) -> ET.Element | None:
    """Безопасно парсит ComicInfo.xml с фоллбэком на санитизацию и lxml-восстановление."""
    if not xml_bytes or _has_disallowed_xml_declarations(xml_bytes):
        return None

    root: ET.Element | None = None
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError as e:
        logger.debug("Прямой разбор ComicInfo.xml не удался, пробуем восстановление: %s", e)
        try:
            text = _decode_fb2_text(xml_bytes)
            low_text = text.lower()
            if "<!doctype" in low_text or "<!entity" in low_text:
                return None
            cleaned = _BARE_AMP_RE.sub("&amp;", text)
            cleaned = _COMIC_XML_DECL_ENC_RE.sub(r"\1\2utf-8\2", cleaned, count=1)
            cleaned_bytes = cleaned.encode("utf-8")
            try:
                root = ET.fromstring(cleaned_bytes)
            except ET.ParseError:
                if HAS_LXML and LXML_ET is not None:
                    parser = LXML_ET.XMLParser(
                        recover=True,
                        resolve_entities=False,
                        no_network=True,
                        load_dtd=False,
                        huge_tree=False,
                    )
                    l_root = LXML_ET.fromstring(cleaned_bytes, parser=parser)
                    if l_root is not None:
                        root = ET.fromstring(LXML_ET.tostring(l_root, encoding="utf-8"))
        except Exception as rec_err:
            logger.debug("Восстановление ComicInfo.xml не удалось: %s", rec_err)
            return None

    if root is None or _local_tag(root).lower() != "comicinfo":
        return None
    return root


def parse_comic_info_xml(xml_bytes: bytes | None) -> dict[str, Any]:
    """Безопасно разбирает ComicInfo.xml в словарь метаданных FBC GUI и комикс-атрибуты."""
    meta = _empty_meta()
    extra: dict[str, Any] = {
        "manga": "",
        "page_count": 0,
        "front_cover_index": None,
        "bookmarks": [],
        "valid_xml": False,
    }
    root = _parse_comic_xml_root(xml_bytes)
    if root is None:
        return {"meta": meta, **extra}

    extra["valid_xml"] = True
    meta["title"] = _child_text_ci(root, "Title")
    meta["series"] = _child_text_ci(root, "Series")
    meta["num"] = _child_text_ci(root, "Number")
    meta["annotation"] = _child_text_ci(root, "Summary")
    meta["publisher"] = _child_text_ci(root, "Publisher")
    meta["lang"] = _child_text_ci(root, "LanguageISO").lower()

    author_raw = (
        _child_text_ci(root, "Writer")
        or _child_text_ci(root, "Penciller")
        or _child_text_ci(root, "Artist")
        or _child_text_ci(root, "Author")
    )
    if author_raw:
        last, first, mid = parse_library_author_name(author_raw, author_order="first_last")
        meta["last"] = last
        meta["first"] = first
        meta["mid"] = mid

    translator_raw = _child_text_ci(root, "Translator")
    if translator_raw:
        t_last, t_first, t_mid = parse_library_author_name(translator_raw, author_order="first_last")
        meta["translator_last"] = t_last
        meta["translator_first"] = t_first
        meta["translator_middle"] = t_mid

    genre_raw = _child_text_ci(root, "Genre")
    if genre_raw:
        parts = [g.strip() for g in re.split(r"[,;]", genre_raw) if g.strip()]
        meta["genres"] = normalize_genre_list(parts)

    extra["manga"] = _child_text_ci(root, "Manga")
    pc_raw = _child_text_ci(root, "PageCount")
    if pc_raw.isdigit():
        extra["page_count"] = int(pc_raw)

    pages_el = _find_child_ci(root, "Pages")
    if pages_el is not None:
        bookmarks: list[tuple[int, str]] = []
        for page_el in pages_el:
            if _local_tag(page_el).lower() != "page":
                continue
            img_idx_raw = (page_el.attrib.get("Image") or "").strip()
            img_idx = int(img_idx_raw) if img_idx_raw.isdigit() else None
            ptype = (page_el.attrib.get("Type") or "").strip().lower()
            if ptype == "frontcover" and img_idx is not None and extra["front_cover_index"] is None:
                extra["front_cover_index"] = img_idx
            bmark = (page_el.attrib.get("Bookmark") or "").strip()
            if bmark and img_idx is not None:
                bookmarks.append((img_idx, bmark))
        bookmarks.sort(key=lambda item: item[0])
        extra["bookmarks"] = bookmarks

    return {"meta": meta, **extra}


def _select_comic_info_entry(infos: list[zipfile.ZipInfo]) -> zipfile.ZipInfo | None:
    candidates: list[zipfile.ZipInfo] = []
    for info in infos:
        if info.is_dir() or not _is_safe_zip_member(info.filename):
            continue
        base = os.path.basename(info.filename.replace("\\", "/")).lower()
        if base == "comicinfo.xml":
            candidates.append(info)
    if not candidates:
        return None
    candidates.sort(key=lambda it: (it.filename.replace("\\", "/").count("/"), it.filename.lower()))
    return candidates[0]


def _list_comic_image_entries(infos: list[zipfile.ZipInfo]) -> list[zipfile.ZipInfo]:
    images: list[zipfile.ZipInfo] = []
    for info in infos:
        if info.is_dir() or not _is_safe_zip_member(info.filename):
            continue
        if info.filename.lower().endswith(COMIC_IMAGE_EXTENSIONS):
            images.append(info)
    images.sort(key=lambda it: _natural_sort_key(it.filename))
    return images


def inspect_cbz(filepath: str) -> dict[str, Any]:
    """Читает CBZ-архив: сортирует страницы, извлекает обложку и метаданные ComicInfo.xml."""
    if not filepath or not os.path.isfile(filepath):
        raise FileNotFoundError(f"CBZ file not found: {filepath}")

    with zipfile.ZipFile(filepath, "r") as zf:
        infos = validate_zip_entries_count(zf)
        image_infos = _list_comic_image_entries(infos)
        if not image_infos:
            raise ValueError(f"CBZ archive contains no supported images: {os.path.basename(filepath)}")

        comic_info_entry = _select_comic_info_entry(infos)
        parsed: dict[str, Any] = {
            "meta": _empty_meta(),
            "manga": "",
            "page_count": 0,
            "front_cover_index": None,
            "valid_xml": False,
        }
        if comic_info_entry is not None:
            xml_bytes = read_zip_entry_streaming(zf, comic_info_entry, max_bytes=MAX_COMIC_XML_BYTES)
            parsed = parse_comic_info_xml(xml_bytes)

        meta = parsed["meta"]
        if not meta.get("title"):
            stem = os.path.splitext(os.path.basename(filepath))[0].strip()
            meta["title"] = stem

        cover_idx = parsed.get("front_cover_index")
        if isinstance(cover_idx, int) and 0 <= cover_idx < len(image_infos):
            cover_info = image_infos[cover_idx]
        else:
            cover_info = image_infos[0]

        cover_bytes: bytes | None = None
        cover_mime: str | None = None
        try:
            raw_cov = read_zip_entry_streaming(zf, cover_info, max_bytes=MAX_COMIC_COVER_BYTES)
            img = open_raster_image_safely(raw_cov, max_pixels=MAX_OPTIMIZE_IMAGE_PIXELS, load=False)
            if img is not None:
                img.close()
            cover_bytes = raw_cov
            cover_mime = _guess_image_mime(cover_info.filename)
        except Exception as e:
            logger.warning("Не удалось прочитать обложку из CBZ %s (%s): %s", filepath, cover_info.filename, e)

    warnings: list[str] = []
    if not str(meta.get("title") or "").strip():
        warnings.append("no_title")
    if not (str(meta.get("last") or "").strip() or str(meta.get("first") or "").strip()):
        warnings.append("no_author")
    if not cover_bytes:
        warnings.append("no_cover")

    return {
        "meta": meta,
        "cover_bytes": cover_bytes,
        "cover_mime": cover_mime,
        "cover_entry": cover_info.filename,
        "page_count": len(image_infos),
        "pages": [info.filename for info in image_infos],
        "comic_info_entry": comic_info_entry.filename if comic_info_entry is not None else None,
        "manga": parsed.get("manga") or "",
        "bookmarks": list(parsed.get("bookmarks") or []),
        "warnings": warnings,
    }


def inspect_cbr(filepath: str) -> dict[str, Any]:
    """Читает CBR-архив (RAR или ZIP-в-CBR): сортирует страницы, извлекает обложку и ComicInfo.xml."""
    if not filepath or not os.path.isfile(filepath):
        raise FileNotFoundError(f"CBR file not found: {filepath}")

    from core.comic_rar import extract_cbr_to_dir, is_zip_renamed_as_cbr

    if is_zip_renamed_as_cbr(filepath):
        return inspect_cbz(filepath)

    tmp_dir = tempfile.mkdtemp(prefix="fbc_cbr_inspect_")
    try:
        rel_files = extract_cbr_to_dir(filepath, tmp_dir)
        safe_files = [rel for rel in rel_files if _is_safe_zip_member(rel)]
        image_rels = sorted(
            [rel for rel in safe_files if rel.lower().endswith(COMIC_IMAGE_EXTENSIONS)],
            key=_natural_sort_key,
        )
        if not image_rels:
            raise ValueError(f"CBR archive contains no supported images: {os.path.basename(filepath)}")

        ci_candidates = [rel for rel in safe_files if os.path.basename(rel).lower() == "comicinfo.xml"]
        ci_candidates.sort(key=lambda r: (r.count("/"), r.lower()))
        comic_info_rel = ci_candidates[0] if ci_candidates else None

        parsed: dict[str, Any] = {
            "meta": _empty_meta(),
            "manga": "",
            "page_count": 0,
            "front_cover_index": None,
            "valid_xml": False,
        }
        if comic_info_rel is not None:
            ci_abs = os.path.join(tmp_dir, *comic_info_rel.split("/"))
            if os.path.isfile(ci_abs) and os.path.getsize(ci_abs) <= MAX_COMIC_XML_BYTES:
                with open(ci_abs, "rb") as fh:
                    parsed = parse_comic_info_xml(fh.read(MAX_COMIC_XML_BYTES))

        meta = parsed["meta"]
        if not meta.get("title"):
            meta["title"] = os.path.splitext(os.path.basename(filepath))[0].strip()

        cover_idx = parsed.get("front_cover_index")
        if isinstance(cover_idx, int) and 0 <= cover_idx < len(image_rels):
            cover_rel = image_rels[cover_idx]
        else:
            cover_rel = image_rels[0]

        cover_bytes: bytes | None = None
        cover_mime: str | None = None
        try:
            cov_abs = os.path.join(tmp_dir, *cover_rel.split("/"))
            if os.path.isfile(cov_abs) and os.path.getsize(cov_abs) <= MAX_COMIC_COVER_BYTES:
                with open(cov_abs, "rb") as fh:
                    raw_cov = fh.read(MAX_COMIC_COVER_BYTES)
                img = open_raster_image_safely(raw_cov, max_pixels=MAX_OPTIMIZE_IMAGE_PIXELS, load=False)
                if img is not None:
                    img.close()
                cover_bytes = raw_cov
                cover_mime = _guess_image_mime(cover_rel)
        except Exception as e:
            logger.warning("Не удалось прочитать обложку из CBR %s (%s): %s", filepath, cover_rel, e)

        warnings: list[str] = []
        if not str(meta.get("title") or "").strip():
            warnings.append("no_title")
        if not (str(meta.get("last") or "").strip() or str(meta.get("first") or "").strip()):
            warnings.append("no_author")
        if not cover_bytes:
            warnings.append("no_cover")

        return {
            "meta": meta,
            "cover_bytes": cover_bytes,
            "cover_mime": cover_mime,
            "cover_entry": cover_rel,
            "page_count": len(image_rels),
            "pages": image_rels,
            "comic_info_entry": comic_info_rel,
            "manga": parsed.get("manga") or "",
            "bookmarks": list(parsed.get("bookmarks") or []),
            "warnings": warnings,
        }
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def inspect_comic(filepath: str) -> dict[str, Any]:
    """Универсальное чтение комикса (.cbz, .cbr или .pdf)."""
    low = str(filepath or "").strip().lower()
    if low.endswith(".pdf"):
        from core.comic_pdf import inspect_pdf_comic

        return inspect_pdf_comic(filepath)
    if low.endswith(".cbr"):
        return inspect_cbr(filepath)
    return inspect_cbz(filepath)


def extract_cbz_metadata_for_kobo(filepath: str) -> dict[str, Any]:
    """Лёгкое чтение метаданных комикса (CBZ/CBR/PDF) для KoboReader.sqlite без декодирования изображений."""
    out: dict[str, Any] = {"title": "", "author": "", "series": "", "series_index": "", "genres": []}
    if not filepath or not os.path.isfile(filepath) or not is_comic_path(filepath):
        return out
    if filepath.lower().endswith(".pdf"):
        from core.comic_pdf import extract_pdf_metadata_for_kobo

        return extract_pdf_metadata_for_kobo(filepath)
    if filepath.lower().endswith(".cbr"):
        try:
            info = inspect_cbr(filepath)
            meta = info.get("meta") or {}
            parts = [str(meta.get(k) or "").strip() for k in ("first", "mid", "last")]
            return {
                "title": str(meta.get("title") or "").strip(),
                "author": " ".join(p for p in parts if p),
                "series": str(meta.get("series") or "").strip(),
                "series_index": str(meta.get("num") or "").strip(),
                "genres": list(meta.get("genres") or []),
            }
        except Exception as e:
            logger.debug("Не удалось прочитать ComicInfo.xml из '%s': %s", os.path.basename(filepath), e)
            return out
    try:
        with zipfile.ZipFile(filepath, "r") as zf:
            infos = validate_zip_entries_count(zf)
            ci_info = _select_comic_info_entry(infos)
            if ci_info is None:
                return out
            xml_bytes = read_zip_entry_streaming(zf, ci_info, max_bytes=MAX_COMIC_XML_BYTES)
    except Exception as e:
        logger.debug("Не удалось прочитать ComicInfo.xml из '%s': %s", os.path.basename(filepath), e)
        return out

    parsed = parse_comic_info_xml(xml_bytes)
    meta = parsed["meta"]
    parts = [str(meta.get(k) or "").strip() for k in ("first", "mid", "last")]
    author = " ".join(p for p in parts if p)
    return {
        "title": str(meta.get("title") or "").strip(),
        "author": author,
        "series": str(meta.get("series") or "").strip(),
        "series_index": str(meta.get("num") or "").strip(),
        "genres": list(meta.get("genres") or []),
    }


def _set_or_remove_ci_tag(root: ET.Element, tag_name: str, value: str) -> None:
    clean = str(value or "").strip()
    existing = _find_child_ci(root, tag_name)
    if clean:
        if existing is None:
            existing = ET.SubElement(root, tag_name)
        existing.text = clean
    elif existing is not None:
        root.remove(existing)


def build_comic_info_xml(
    meta: Mapping[str, Any],
    existing_xml_bytes: bytes | None = None,
    *,
    page_count: int | None = None,
    manga: str | None = None,
    page_bookmarks: Sequence[tuple[int, str]] | None = None,
) -> bytes:
    """Формирует ComicInfo.xml из метаданных FBC GUI, сохраняя дополнительные теги исходного файла."""
    root = _parse_comic_xml_root(existing_xml_bytes)
    if root is None:
        root = ET.Element("ComicInfo")

    _set_or_remove_ci_tag(root, "Title", str(meta.get("title") or ""))
    _set_or_remove_ci_tag(root, "Series", str(meta.get("series") or ""))
    _set_or_remove_ci_tag(root, "Number", str(meta.get("num") or "") if meta.get("series") else "")

    author_parts = [str(meta.get(k) or "").strip() for k in ("first", "mid", "last")]
    author_str = " ".join(p for p in author_parts if p)
    _set_or_remove_ci_tag(root, "Writer", author_str)

    tr_parts = [str(meta.get(k) or "").strip() for k in ("translator_first", "translator_middle", "translator_last")]
    tr_str = " ".join(p for p in tr_parts if p)
    _set_or_remove_ci_tag(root, "Translator", tr_str)

    _set_or_remove_ci_tag(root, "Summary", str(meta.get("annotation") or ""))
    if "publisher" in meta:
        _set_or_remove_ci_tag(root, "Publisher", str(meta.get("publisher") or ""))
    _set_or_remove_ci_tag(root, "LanguageISO", str(meta.get("lang") or "").lower())

    genres = normalize_genre_list(meta.get("genres"))
    _set_or_remove_ci_tag(root, "Genre", ", ".join(genres))

    if page_count is not None and int(page_count) > 0:
        _set_or_remove_ci_tag(root, "PageCount", str(int(page_count)))

    if manga is not None:
        _set_or_remove_ci_tag(root, "Manga", str(manga or ""))

    if page_bookmarks is not None:
        existing_pages = _find_child_ci(root, "Pages")
        if existing_pages is not None:
            root.remove(existing_pages)
        cleaned_bmarks: list[tuple[int, str]] = []
        seen_idx: set[int] = set()
        for raw_idx, raw_title in page_bookmarks:
            try:
                idx = int(raw_idx)
            except (TypeError, ValueError):
                continue
            title = str(raw_title or "").strip()
            if idx < 0 or not title or idx in seen_idx:
                continue
            seen_idx.add(idx)
            cleaned_bmarks.append((idx, title))
        cleaned_bmarks.sort(key=lambda item: item[0])
        if cleaned_bmarks:
            pages_el = ET.SubElement(root, "Pages")
            has_zero = any(idx == 0 for idx, _ in cleaned_bmarks)
            if not has_zero:
                ET.SubElement(pages_el, "Page", {"Image": "0", "Type": "FrontCover"})
            for idx, title in cleaned_bmarks:
                attrs = {"Image": str(idx), "Bookmark": title}
                if idx == 0:
                    attrs["Type"] = "FrontCover"
                ET.SubElement(pages_el, "Page", attrs)

    ET.indent(root, space="  ")
    return serialize_xml_with_namespaces(root)


def save_cbz_metadata_to_source(
    filepath: str,
    meta: Mapping[str, Any],
    *,
    cover_bytes: bytes | None = None,
    cover_mime: str = "image/jpeg",
    cover_modified: bool = False,
) -> str:
    """Атомарно обновляет ComicInfo.xml (и опционально обложку) внутри исходного файла .cbz."""
    if not filepath or not os.path.isfile(filepath):
        raise FileNotFoundError(f"Исходный файл CBZ не найден: {filepath}")

    orig_mode = None
    if os.name != "nt":
        try:
            orig_mode = stat.S_IMODE(os.stat(filepath).st_mode)
        except OSError:
            orig_mode = 0o644

    parent_dir = os.path.dirname(os.path.abspath(filepath)) or "."
    fd, tmp_cbz = tempfile.mkstemp(prefix=".fbc_save_", suffix=".cbz", dir=parent_dir)
    os.close(fd)

    try:
        with zipfile.ZipFile(filepath, "r") as zin:
            infos = validate_zip_entries_count(zin)
            image_infos = _list_comic_image_entries(infos)
            ci_info = _select_comic_info_entry(infos)

            existing_ci_bytes: bytes | None = None
            front_cover_idx: int | None = None
            if ci_info is not None:
                existing_ci_bytes = read_zip_entry_streaming(zin, ci_info, max_bytes=MAX_COMIC_XML_BYTES)
                front_cover_idx = parse_comic_info_xml(existing_ci_bytes).get("front_cover_index")

            new_ci_bytes = build_comic_info_xml(
                meta,
                existing_xml_bytes=existing_ci_bytes,
                page_count=len(image_infos) if image_infos else None,
            )
            ci_target_name = ci_info.filename if ci_info is not None else "ComicInfo.xml"

            cover_target_name: str | None = None
            cover_new_name: str | None = None
            if cover_modified and cover_bytes:
                new_ext = _MIME_TO_EXT.get(str(cover_mime or "image/jpeg").strip().lower(), ".jpg")
                if image_infos:
                    if isinstance(front_cover_idx, int) and 0 <= front_cover_idx < len(image_infos):
                        cov_info = image_infos[front_cover_idx]
                    else:
                        cov_info = image_infos[0]
                    cover_target_name = cov_info.filename
                    stem, _old_ext = os.path.splitext(cover_target_name)
                    cover_new_name = stem + new_ext
                else:
                    cover_new_name = f"0000_cover{new_ext}"

            budget = ZipReadBudget(
                max_total_bytes=MAX_COMIC_ARCHIVE_TOTAL_BYTES,
                max_entry_bytes=MAX_COMIC_COVER_BYTES * 4,
            )
            wrote_ci = False
            wrote_cover = False
            with zipfile.ZipFile(tmp_cbz, "w") as zout:
                for info in infos:
                    if not _is_safe_zip_member(info.filename):
                        continue
                    if ci_info is not None and info.filename == ci_info.filename:
                        zout.writestr(ci_target_name, new_ci_bytes, compress_type=zipfile.ZIP_DEFLATED)
                        wrote_ci = True
                        continue
                    if cover_target_name is not None and info.filename == cover_target_name and cover_bytes:
                        zout.writestr(
                            cover_new_name or cover_target_name,
                            cover_bytes,
                            compress_type=zipfile.ZIP_STORED,
                        )
                        wrote_cover = True
                        continue
                    if info.is_dir():
                        zout.writestr(info, b"")
                        continue
                    raw_entry = read_zip_entry_streaming(zin, info, max_bytes=budget.max_entry_bytes, budget=budget)
                    zout.writestr(info, raw_entry, compress_type=info.compress_type)

                if not wrote_ci:
                    zout.writestr(ci_target_name, new_ci_bytes, compress_type=zipfile.ZIP_DEFLATED)
                if cover_modified and cover_bytes and not wrote_cover and cover_new_name:
                    zout.writestr(cover_new_name, cover_bytes, compress_type=zipfile.ZIP_STORED)

        with zipfile.ZipFile(tmp_cbz, "r") as zchk:
            bad_member = zchk.testzip()
            if bad_member is not None:
                raise RuntimeError(f"Ошибка проверки целостности CBZ ({bad_member})")

        if orig_mode is not None:
            try:
                os.chmod(tmp_cbz, orig_mode)
            except OSError:
                pass
        atomic_replace(tmp_cbz, filepath)
    except Exception:
        if os.path.exists(tmp_cbz):
            try:
                os.remove(tmp_cbz)
            except OSError:
                pass
        raise

    logger.info("Метаданные ComicInfo.xml сохранены в исходный CBZ: %s", os.path.basename(filepath))
    return filepath
