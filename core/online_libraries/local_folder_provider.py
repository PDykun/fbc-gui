"""Провайдер локальной папки-библиотеки (книги и комиксы CBZ/CBR) для подсистемы библиотек."""

from __future__ import annotations

import json
import os
import re
import shutil
import time
import zipfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from core.comic_importer import (
    MAX_COMIC_XML_BYTES,
    _list_comic_image_entries,
    _select_comic_info_entry,
    inspect_comic,
    parse_comic_info_xml,
)
from core.comic_rar import convert_cbr_to_cbz, is_zip_renamed_as_cbr
from core.doc_common import _infer_author_title_from_filename
from core.epub_opf import _find_opf_path, _parse_opf_package
from core.epub_xml_utils import _effective_build_zip_index, _effective_zip_limits
from core.fb2.metadata import (
    copy_meta_dict,
    save_book_changes_to_source,
)
from core.fb2.metadata import (
    parse_metadata as parse_fb2_metadata,
)
from core.fb2.xml_io import detect_source_format, extract_cover_from_fb2, load_book_xml
from core.fb3_importer import extract_fb3_metadata_and_cover
from core.fs_utils import ensure_within_dir, prepare_windows_io_path, split_ebook_ext
from core.logger import get_logger
from core.metadata_models import parse_comic_query
from core.online_libraries.base import (
    OnlineLibraryError,
    OnlineLibraryProvider,
    register_provider,
)
from core.online_libraries.credentials import OnlineLibraryCredentials
from core.online_libraries.models import (
    MEDIA_TYPE_COMIC,
    MEDIA_TYPE_TEXT,
    PROVIDER_LOCAL_FOLDER,
    LibrarySourceConfig,
    RemoteBook,
    SyncResult,
    get_book_local_files,
)
from core.online_libraries.storage import (
    build_book_target_path,
    resolve_non_colliding_path,
)
from core.zip_security import (
    DEFAULT_MAX_ZIP_ENTRIES,
    ZipReadBudget,
    read_zip_entry_streaming,
    validate_zip_entries_count,
)

logger = get_logger("online_libraries.local_folder")

LOCAL_TEXT_FORMATS = frozenset(
    {
        "fb2",
        "fb2.zip",
        "fb3",
        "fb3.zip",
        "epub",
        "mobi",
        "prc",
        "azw",
        "azw3",
        "docx",
        "txt",
        "md",
    }
)
LOCAL_COMIC_FORMATS = frozenset({"cbz", "cbr", "pdf"})
LOCAL_SUPPORTED_FORMATS = LOCAL_TEXT_FORMATS | LOCAL_COMIC_FORMATS
LOCAL_WRITABLE_FORMATS = frozenset({"cbz", "fb2", "fb2.zip", "fb3", "epub", "docx", "md"})

_SKIP_DIR_NAMES = frozenset({"__macosx", ".git", ".svn", ".hg", "@eadir", "#recycle", "$recycle.bin"})
_SKIP_FILE_NAMES = frozenset({"thumbs.db", ".ds_store", "desktop.ini"})

_FB2_HEAD_READ_BYTES = 256 * 1024  # 256 КБ достаточно для <description> любого FB2
_FB2_DESC_END_RE = re.compile(rb"</(?:[A-Za-z0-9_.-]+:)?description\s*>", re.IGNORECASE)


def classify_local_file_format(filename: str) -> tuple[str, str] | None:
    """Возвращает ``(format_name, media_type)`` для поддерживаемого файла или ``None``."""
    name = str(filename or "").strip()
    if not name or name.startswith(".") or name.lower() in _SKIP_FILE_NAMES:
        return None
    _stem, ext = split_ebook_ext(name)
    fmt = ext.lower().lstrip(".")
    if fmt in LOCAL_COMIC_FORMATS:
        return fmt, MEDIA_TYPE_COMIC
    if fmt in LOCAL_TEXT_FORMATS:
        return fmt, MEDIA_TYPE_TEXT
    return None


def _is_hidden_or_system_name(name: str) -> bool:
    low = str(name or "").strip().lower()
    if not low or low.startswith("."):
        return True
    return low in _SKIP_DIR_NAMES or low in _SKIP_FILE_NAMES


def _format_person_name(first: str = "", mid: str = "", last: str = "") -> str:
    parts = [str(p or "").strip() for p in (first, mid, last) if str(p or "").strip()]
    return " ".join(parts)


def _fallback_filename_meta(filepath: str) -> dict[str, Any]:
    authors_tuples, title = _infer_author_title_from_filename(filepath)
    authors = [
        _format_person_name(f, m, l)
        for f, m, l in authors_tuples
        if _format_person_name(f, m, l)
    ]
    return {
        "title": title,
        "authors": tuple(authors),
        "series": "",
        "series_index": "",
        "genres": (),
        "lang": "",
        "annotation": "",
        "year": "",
        "extra": {},
    }


def _extract_fb2_head_bytes(filepath: str, is_zip: bool) -> bytes:
    io_path = prepare_windows_io_path(filepath)
    if not is_zip:
        with open(io_path, "rb") as fh:
            return fh.read(_FB2_HEAD_READ_BYTES)
    with zipfile.ZipFile(io_path, "r") as zf:
        infos = validate_zip_entries_count(zf, max_entries=DEFAULT_MAX_ZIP_ENTRIES)
        target = next(
            (i for i in infos if not i.is_dir() and i.filename.lower().endswith(".fb2")),
            None,
        )
        if target is None:
            return b""
        with zf.open(target, "r") as member:
            return member.read(_FB2_HEAD_READ_BYTES)


def _slice_fb2_description_document(raw_head: bytes) -> bytes:
    """Если прочитан не весь FB2, аккуратно закрывает корневой элемент после ``</description>``."""
    if not raw_head:
        return b""
    m = _FB2_DESC_END_RE.search(raw_head)
    if m is None:
        return raw_head
    prefix = raw_head[: m.end()]
    if b"</FictionBook>" in raw_head:
        return raw_head
    return prefix + b"</FictionBook>"


def _extract_fb2_meta(filepath: str, *, is_zip: bool) -> dict[str, Any]:
    raw_head = _extract_fb2_head_bytes(filepath, is_zip=is_zip)
    if not raw_head:
        return _fallback_filename_meta(filepath)
    meta = parse_fb2_metadata(_slice_fb2_description_document(raw_head))
    author = _format_person_name(meta.get("first", ""), meta.get("mid", ""), meta.get("last", ""))
    title = str(meta.get("title") or "").strip()
    if not title:
        fb = _fallback_filename_meta(filepath)
        title = fb["title"]
        if not author and fb["authors"]:
            author = fb["authors"][0]
    extra: dict[str, Any] = {}
    if meta.get("publisher"):
        extra["publisher"] = str(meta["publisher"]).strip()
    if meta.get("isbn"):
        extra["isbn"] = str(meta["isbn"]).strip()
    return {
        "title": title,
        "authors": (author,) if author else (),
        "series": str(meta.get("series") or "").strip(),
        "series_index": str(meta.get("num") or "").strip(),
        "genres": tuple(str(g).strip() for g in (meta.get("genres") or ()) if str(g).strip()),
        "lang": str(meta.get("lang") or "").strip().lower(),
        "annotation": str(meta.get("annotation") or "").strip(),
        "year": "",
        "extra": extra,
    }


def _extract_fb3_meta(filepath: str) -> dict[str, Any]:
    io_path = prepare_windows_io_path(filepath)
    meta, _cover_bytes, _cover_mime = extract_fb3_metadata_and_cover(io_path, include_cover=False)
    author = _format_person_name(meta.get("first", ""), meta.get("mid", ""), meta.get("last", ""))
    title = str(meta.get("title") or "").strip()
    if not title:
        fb = _fallback_filename_meta(filepath)
        title = fb["title"]
        if not author and fb["authors"]:
            author = fb["authors"][0]
    extra: dict[str, Any] = {}
    if meta.get("publisher"):
        extra["publisher"] = str(meta["publisher"]).strip()
    if meta.get("isbn"):
        extra["isbn"] = str(meta["isbn"]).strip()
    return {
        "title": title,
        "authors": (author,) if author else (),
        "series": str(meta.get("series") or "").strip(),
        "series_index": str(meta.get("num") or "").strip(),
        "genres": tuple(str(g).strip() for g in (meta.get("genres") or ()) if str(g).strip()),
        "lang": str(meta.get("lang") or "").strip().lower(),
        "annotation": str(meta.get("annotation") or "").strip(),
        "year": "",
        "extra": extra,
    }


def _extract_epub_meta(filepath: str) -> dict[str, Any]:
    io_path = prepare_windows_io_path(filepath)
    _, max_entry, max_total = _effective_zip_limits()
    budget = ZipReadBudget(max_total_bytes=max_total, max_entry_bytes=max_entry)
    with zipfile.ZipFile(io_path, "r") as zf:
        zindex = _effective_build_zip_index(zf)
        opf_path = _find_opf_path(zf, zindex, budget=budget)
        pkg = _parse_opf_package(zf, zindex, opf_path, budget=budget)
    authors_raw = pkg.get("authors") or []
    authors = [
        _format_person_name(f, m, l)
        for f, m, l in authors_raw
        if _format_person_name(f, m, l)
    ]
    title = str(pkg.get("title") or "").strip()
    if not title:
        fb = _fallback_filename_meta(filepath)
        title = fb["title"]
        if not authors and fb["authors"]:
            authors = list(fb["authors"])
    extra: dict[str, Any] = {}
    if pkg.get("publisher"):
        extra["publisher"] = str(pkg["publisher"]).strip()
    if pkg.get("isbn"):
        extra["isbn"] = str(pkg["isbn"]).strip()
    return {
        "title": title,
        "authors": tuple(authors),
        "series": str(pkg.get("series") or "").strip(),
        "series_index": str(pkg.get("series_num") or "").strip(),
        "genres": tuple(str(g).strip() for g in (pkg.get("genres") or ()) if str(g).strip()),
        "lang": str(pkg.get("lang") or "").strip().lower(),
        "annotation": str(pkg.get("annotation") or "").strip(),
        "year": "",
        "extra": extra,
    }


def _extract_cbz_meta(filepath: str) -> dict[str, Any]:
    io_path = prepare_windows_io_path(filepath)
    with zipfile.ZipFile(io_path, "r") as zf:
        infos = validate_zip_entries_count(zf, max_entries=DEFAULT_MAX_ZIP_ENTRIES)
        image_entries = _list_comic_image_entries(infos)
        ci_info = _select_comic_info_entry(infos)
        parsed: dict[str, Any] = {}
        has_comic_info = False
        if ci_info is not None:
            raw_xml = read_zip_entry_streaming(zf, ci_info, max_bytes=MAX_COMIC_XML_BYTES)
            parsed = parse_comic_info_xml(raw_xml)
            has_comic_info = bool(parsed.get("valid_xml"))

    meta = parsed.get("meta") if isinstance(parsed.get("meta"), dict) else {}
    author = _format_person_name(
        meta.get("first", ""),
        meta.get("mid", ""),
        meta.get("last", ""),
    )
    title = str(meta.get("title") or "").strip()
    series = str(meta.get("series") or "").strip()
    series_index = str(meta.get("num") or "").strip()
    year = str(meta.get("year") or "").strip()

    if not title or (not series and not author):
        q = parse_comic_query(os.path.basename(filepath))
        if not title:
            title = q.title or split_ebook_ext(os.path.basename(filepath))[0]
        if not series and q.series:
            series = q.series
        if not series_index and q.issue:
            series_index = q.issue
        if not author and q.author:
            author = q.author
        if not year and q.year:
            year = q.year

    extra: dict[str, Any] = {
        "is_comic": True,
        "has_comic_info": has_comic_info,
        "page_count": len(image_entries),
    }
    if meta.get("publisher"):
        extra["publisher"] = str(meta["publisher"]).strip()
    if parsed.get("manga"):
        extra["manga"] = str(parsed["manga"]).strip()
    return {
        "title": title,
        "authors": (author,) if author else (),
        "series": series,
        "series_index": series_index,
        "genres": tuple(str(g).strip() for g in (meta.get("genres") or ()) if str(g).strip()),
        "lang": str(meta.get("lang") or "").strip().lower(),
        "annotation": str(meta.get("annotation") or "").strip(),
        "year": year,
        "extra": extra,
    }


def _extract_cbr_meta(filepath: str) -> dict[str, Any]:
    io_path = prepare_windows_io_path(filepath)
    if is_zip_renamed_as_cbr(io_path):
        return _extract_cbz_meta(filepath)
    # Для нативных RAR-архивов не распаковываем весь файл при сканировании папки:
    # быстро разбираем серию/том/год/название из имени файла.
    q = parse_comic_query(os.path.basename(filepath))
    title = q.title or split_ebook_ext(os.path.basename(filepath))[0]
    authors = (q.author,) if q.author else ()
    return {
        "title": title,
        "authors": authors,
        "series": q.series or "",
        "series_index": q.issue or "",
        "genres": (),
        "lang": "",
        "annotation": "",
        "year": q.year or "",
        "extra": {
            "is_comic": True,
            "has_comic_info": False,
        },
    }


def _extract_pdf_meta(filepath: str) -> dict[str, Any]:
    from core.comic_pdf import PdfComicReader, _build_meta_from_pdf_dict

    io_path = prepare_windows_io_path(filepath)
    with PdfComicReader(io_path) as reader:
        meta = _build_meta_from_pdf_dict(reader.raw_metadata, filepath)
        page_count = reader.page_count

    author = _format_person_name(meta.get("first", ""), meta.get("mid", ""), meta.get("last", ""))
    title = str(meta.get("title") or "").strip()
    series = str(meta.get("series") or "").strip()
    series_index = str(meta.get("num") or "").strip()
    year = str(meta.get("year") or "").strip()
    if not title or (not series and not author):
        q = parse_comic_query(os.path.basename(filepath))
        if not title:
            title = q.title or split_ebook_ext(os.path.basename(filepath))[0]
        if not series and q.series:
            series = q.series
        if not series_index and q.issue:
            series_index = q.issue
        if not author and q.author:
            author = q.author
        if not year and q.year:
            year = q.year

    return {
        "title": title,
        "authors": (author,) if author else (),
        "series": series,
        "series_index": series_index,
        "genres": tuple(str(g).strip() for g in (meta.get("genres") or ()) if str(g).strip()),
        "lang": str(meta.get("lang") or "").strip().lower(),
        "annotation": str(meta.get("annotation") or "").strip(),
        "year": year,
        "extra": {
            "is_comic": True,
            "has_comic_info": False,
            "page_count": page_count,
        },
    }


def extract_local_file_metadata(filepath: str, fmt: str) -> dict[str, Any]:
    """Быстро извлекает метаданные локального файла без полного парсинга тела книги."""
    norm = str(fmt or "").strip().lower().lstrip(".")
    try:
        if norm == "cbz":
            return _extract_cbz_meta(filepath)
        if norm == "cbr":
            return _extract_cbr_meta(filepath)
        if norm == "pdf":
            return _extract_pdf_meta(filepath)
        if norm == "fb2":
            return _extract_fb2_meta(filepath, is_zip=False)
        if norm == "fb2.zip":
            return _extract_fb2_meta(filepath, is_zip=True)
        if norm in ("fb3", "fb3.zip"):
            return _extract_fb3_meta(filepath)
        if norm == "epub":
            return _extract_epub_meta(filepath)
    except Exception as exc:
        logger.debug("Не удалось разобрать метаданные %s (%s): %s", filepath, norm, exc)
    return _fallback_filename_meta(filepath)


_MAX_PREVIEW_COVER_BYTES = 20 * 1024 * 1024


def _extract_epub_cover_and_annotation(filepath: str) -> dict[str, Any]:
    io_path = prepare_windows_io_path(filepath)
    _, max_entry, max_total = _effective_zip_limits()
    budget = ZipReadBudget(max_total_bytes=max_total, max_entry_bytes=max_entry)
    cover_bytes: bytes | None = None
    cover_mime = ""
    with zipfile.ZipFile(io_path, "r") as zf:
        zindex = _effective_build_zip_index(zf)
        opf_path = _find_opf_path(zf, zindex, budget=budget)
        pkg = _parse_opf_package(zf, zindex, opf_path, budget=budget)
        cov_path = str(pkg.get("cover_path") or "").strip()
        if cov_path and cov_path in zindex:
            try:
                cover_bytes = read_zip_entry_streaming(
                    zf,
                    zindex[cov_path],
                    max_bytes=min(_MAX_PREVIEW_COVER_BYTES, max_entry),
                    budget=budget,
                )
                cover_mime = str(pkg.get("cover_mime") or "image/jpeg").strip()
            except Exception:
                cover_bytes = None
                cover_mime = ""
    return {
        "annotation": str(pkg.get("annotation") or "").strip(),
        "cover_bytes": cover_bytes,
        "cover_mime": cover_mime,
    }


def extract_local_file_preview(filepath: str, fmt: str = "") -> dict[str, Any]:
    """Извлекает обложку, аннотацию и краткие техпараметры локального файла для карточки превью."""
    result: dict[str, Any] = {
        "annotation": "",
        "cover_bytes": None,
        "cover_mime": "",
        "page_count": 0,
        "manga": "",
        "size_bytes": 0,
    }
    if not filepath or not os.path.isfile(filepath):
        return result

    io_path = prepare_windows_io_path(filepath)
    try:
        result["size_bytes"] = max(0, int(os.path.getsize(io_path)))
    except OSError:
        pass

    norm = str(fmt or "").strip().lower().lstrip(".")
    if not norm:
        _stem, ext = split_ebook_ext(os.path.basename(filepath))
        norm = ext.lower().lstrip(".")

    try:
        if norm in ("cbz", "cbr", "pdf"):
            info = inspect_comic(filepath)
            meta = info.get("meta") if isinstance(info.get("meta"), dict) else {}
            result["annotation"] = str(meta.get("annotation") or "").strip()
            result["cover_bytes"] = info.get("cover_bytes")
            result["cover_mime"] = str(info.get("cover_mime") or "")
            result["page_count"] = int(info.get("page_count") or 0)
            result["manga"] = str(info.get("manga") or "")
            return result
        if norm in ("fb3", "fb3.zip"):
            meta, cover_bytes, cover_mime = extract_fb3_metadata_and_cover(io_path, include_cover=True)
            result["annotation"] = str(meta.get("annotation") or "").strip()
            result["cover_bytes"] = cover_bytes
            result["cover_mime"] = str(cover_mime or "")
            return result
        if norm == "epub":
            ep = _extract_epub_cover_and_annotation(filepath)
            result.update(ep)
            return result
        xml_bytes = load_book_xml(filepath, None)
        if xml_bytes:
            meta = parse_fb2_metadata(xml_bytes)
            cover_bytes, cover_mime = extract_cover_from_fb2(xml_bytes)
            result["annotation"] = str(meta.get("annotation") or "").strip()
            result["cover_bytes"] = cover_bytes
            result["cover_mime"] = str(cover_mime or "")
    except Exception as exc:
        logger.debug("Не удалось извлечь превью для %s (%s): %s", filepath, norm, exc)
    return result


def build_remote_book_from_local_file(
    source_id: str,
    abs_path: str,
    *,
    root_dir: str = "",
    remote_id: str = "",
    now: float | None = None,
    prev_extra: Mapping[str, Any] | None = None,
    base_book: RemoteBook | None = None,
) -> RemoteBook:
    """Строит ``RemoteBook`` из локального файла книги или комикса на диске."""
    norm_abs = os.path.abspath(abs_path)
    classified = classify_local_file_format(os.path.basename(norm_abs))
    if classified is None:
        raise OnlineLibraryError(f"Неподдерживаемый формат файла: {os.path.basename(norm_abs)}")
    fmt, mtype = classified

    st = os.stat(prepare_windows_io_path(norm_abs))
    size_bytes = max(0, int(st.st_size))
    mtime_ns = max(0, int(st.st_mtime_ns))
    ts = time.time() if now is None else float(now)

    rel_posix = ""
    if root_dir:
        norm_root = os.path.abspath(os.path.expanduser(root_dir))
        try:
            ensure_within_dir(norm_root, norm_abs)
            rel_posix = os.path.relpath(norm_abs, norm_root).replace("\\", "/")
        except ValueError:
            rel_posix = ""
    rid = str(remote_id or rel_posix or os.path.basename(norm_abs)).strip()

    meta = extract_local_file_metadata(norm_abs, fmt)
    extra_dict: dict[str, Any] = dict(prev_extra or {})
    extra_dict.update(meta.get("extra") or {})
    if rel_posix:
        extra_dict["rel_path"] = rel_posix

    avail_fmts = (fmt,)
    cover_url = ""
    download_urls: dict[str, str] = {}
    if base_book is not None:
        if base_book.available_formats:
            avail_fmts = tuple(base_book.available_formats)
        cover_url = base_book.cover_url
        download_urls = dict(base_book.download_urls or {})

    return RemoteBook(
        source_id=source_id,
        remote_id=rid,
        title=str(meta.get("title") or split_ebook_ext(os.path.basename(norm_abs))[0]),
        authors=tuple(meta.get("authors") or ()),
        series=str(meta.get("series") or ""),
        series_index=str(meta.get("series_index") or ""),
        genres=tuple(meta.get("genres") or ()),
        lang=str(meta.get("lang") or ""),
        annotation=str(meta.get("annotation") or ""),
        cover_url=cover_url,
        download_urls=download_urls,
        media_type=mtype,
        available_formats=avail_fmts,
        is_drm_only=False,
        size_bytes=size_bytes,
        year=str(meta.get("year") or ""),
        local_path=norm_abs,
        local_format=fmt,
        local_size=size_bytes,
        local_mtime_ns=mtime_ns,
        downloaded_at=ts,
        extra_json=json.dumps(extra_dict, ensure_ascii=False),
    )


def load_local_book_for_edit(book: RemoteBook) -> dict[str, Any]:
    """Загружает локальную книгу или комикс в структуру ``data`` для ``BookEditDialog``."""
    path = str(book.local_path or "").strip()
    if not path or not os.path.isfile(path):
        raise OnlineLibraryError(f"Локальный файл не найден: {path or book.remote_id}")

    _stem, ext = split_ebook_ext(os.path.basename(path))
    fmt = str(book.local_format or ext.lstrip(".")).strip().lower().lstrip(".")
    if fmt not in LOCAL_WRITABLE_FORMATS:
        raise OnlineLibraryError(f"Формат .{fmt or '?'} не поддерживает прямую запись метаданных.")

    source_key = os.path.abspath(path)
    display_name = os.path.basename(path)

    if fmt == "cbz":
        info = inspect_comic(path)
        file_meta = copy_meta_dict(info["meta"])
        cover_bytes = info.get("cover_bytes")
        cover_mime = info.get("cover_mime")
        return {
            "path": path,
            "archive_entry": None,
            "source_key": source_key,
            "display_name": display_name,
            "source_format": "CBZ",
            "is_comic": True,
            "comic_manga": str(info.get("manga") or ""),
            "page_count": int(info.get("page_count") or 0),
            "from_library": True,
            "meta": copy_meta_dict(file_meta),
            "orig_meta": copy_meta_dict(file_meta),
            "baseline_meta": copy_meta_dict(file_meta),
            "orig_cover_bytes": cover_bytes,
            "orig_cover_mime": cover_mime,
            "cover_bytes": cover_bytes,
            "cover_mime": cover_mime,
            "cover_modified": False,
            "warnings": list(info.get("warnings") or ()),
        }

    if fmt == "fb3":
        meta, cover_bytes, cover_mime = extract_fb3_metadata_and_cover(
            prepare_windows_io_path(path), include_cover=True
        )
        file_meta = copy_meta_dict(meta)
        return {
            "path": path,
            "archive_entry": None,
            "source_key": source_key,
            "display_name": display_name,
            "source_format": "FB3",
            "from_library": True,
            "meta": copy_meta_dict(file_meta),
            "orig_meta": copy_meta_dict(file_meta),
            "baseline_meta": copy_meta_dict(file_meta),
            "orig_cover_bytes": cover_bytes,
            "orig_cover_mime": cover_mime,
            "cover_bytes": cover_bytes,
            "cover_mime": cover_mime,
            "cover_modified": False,
            "warnings": [],
        }

    xml_bytes = load_book_xml(path, None)
    if not xml_bytes:
        raise OnlineLibraryError(f"Не удалось прочитать файл для редактирования: {display_name}")
    file_meta = copy_meta_dict(parse_fb2_metadata(xml_bytes))
    cover_bytes, cover_mime = extract_cover_from_fb2(xml_bytes)
    return {
        "path": path,
        "archive_entry": None,
        "source_key": source_key,
        "display_name": display_name,
        "source_format": detect_source_format(path),
        "from_library": True,
        "meta": copy_meta_dict(file_meta),
        "orig_meta": copy_meta_dict(file_meta),
        "baseline_meta": copy_meta_dict(file_meta),
        "orig_cover_bytes": cover_bytes,
        "orig_cover_mime": cover_mime,
        "cover_bytes": cover_bytes,
        "cover_mime": cover_mime,
        "cover_modified": False,
        "warnings": [],
    }


def apply_local_book_edit_and_sync(
    data: dict[str, Any],
    book: RemoteBook,
    *,
    catalog_index: Any = None,
    root_dir: str = "",
) -> RemoteBook:
    """Атомарно сохраняет метаданные/обложку в исходный файл и сразу обновляет кэш-каталог."""
    save_book_changes_to_source(data, mutate=True)

    prev_extra: dict[str, Any] = {}
    if book.extra_json:
        try:
            parsed = json.loads(book.extra_json)
            if isinstance(parsed, dict):
                prev_extra = parsed
        except (ValueError, TypeError):
            prev_extra = {}

    updated = build_remote_book_from_local_file(
        book.source_id,
        book.local_path,
        root_dir=root_dir,
        remote_id=book.remote_id,
        prev_extra=prev_extra,
        base_book=book,
    )
    if catalog_index is not None:
        catalog_index.upsert_books(updated.source_id, [updated], prune_missing=False)
    return updated


def convert_local_cbr_to_cbz_and_sync(
    book: RemoteBook,
    *,
    catalog_index: Any = None,
    root_dir: str = "",
) -> RemoteBook:
    """Конвертирует локальный ``.cbr`` в ``.cbz`` рядом с исходником и добавляет его в кэш-каталог."""
    path = str(book.local_path or "").strip()
    if not path or not os.path.isfile(path):
        raise OnlineLibraryError(f"Локальный файл не найден: {path or book.remote_id}")
    if not path.lower().endswith(".cbr"):
        raise OnlineLibraryError("Конвертация CBR → CBZ доступна только для файлов .cbr.")

    cbz_path = convert_cbr_to_cbz(path, overwrite=False)
    new_book = build_remote_book_from_local_file(
        book.source_id,
        cbz_path,
        root_dir=root_dir,
    )
    if catalog_index is not None:
        catalog_index.upsert_books(new_book.source_id, [new_book], prune_missing=False)
    return new_book


@dataclass(frozen=True)
class LocalOrganizeItemResult:
    """Результат упорядочивания одного файла в локальной папке-библиотеке."""

    old_remote_id: str
    new_remote_id: str
    old_path: str
    new_path: str
    status: str  # moved | already_in_place | skipped | failed
    error: str = ""
    book: RemoteBook | None = None


@dataclass(frozen=True)
class LocalOrganizeSummary:
    """Сводка по операции упорядочивания локальных файлов по шаблону пути."""

    total: int = 0
    moved: int = 0
    already_in_place: int = 0
    skipped: int = 0
    failed: int = 0
    removed_dirs: int = 0
    items: tuple[LocalOrganizeItemResult, ...] = ()


def _samefile_safe(path_a: str, path_b: str) -> bool:
    try:
        return os.path.samefile(prepare_windows_io_path(path_a), prepare_windows_io_path(path_b))
    except OSError:
        return False


def _cleanup_empty_parent_dirs(start_dir: str, root_dir: str) -> int:
    """Удаляет опустевшие подпапки строго внутри root_dir (не затрагивая саму root_dir)."""
    abs_root = os.path.abspath(root_dir)
    cur = os.path.abspath(start_dir)
    removed = 0
    while cur and cur != abs_root:
        try:
            ensure_within_dir(abs_root, cur)
        except ValueError:
            break
        try:
            os.rmdir(prepare_windows_io_path(cur))
            removed += 1
        except OSError:
            break
        parent = os.path.dirname(cur)
        if not parent or parent == cur:
            break
        cur = parent
    return removed


def organize_local_folder_books(
    source: LibrarySourceConfig,
    books: Sequence[RemoteBook],
    *,
    catalog_index: Any = None,
    user_state: Any = None,
    filename_tokens: Sequence[dict] | None = None,
    app_filename_mode: str = "",
    progress_callback: Callable[[int, int, str], None] | None = None,
    cancel_event=None,
) -> LocalOrganizeSummary:
    """Перемещает и переименовывает выбранные файлы локальной папки по шаблону с переиндексацией."""
    raw_root = str(source.custom_dir or "").strip()
    if not raw_root:
        raise OnlineLibraryError("Не указана локальная папка библиотеки.")
    root_dir = os.path.abspath(os.path.expanduser(raw_root))
    if not os.path.isdir(root_dir):
        raise OnlineLibraryError(f"Локальная папка не найдена: {root_dir}")

    book_list = list(books or ())
    total = len(book_list)
    results: list[LocalOrganizeItemResult] = []
    moved = 0
    already_in_place = 0
    skipped = 0
    failed = 0
    removed_dirs = 0

    old_ids_to_delete: list[str] = []
    books_to_upsert: list[RemoteBook] = []

    for idx, book in enumerate(book_list, start=1):
        if cancel_event is not None and cancel_event.is_set():
            skipped += total - (idx - 1)
            break

        src_raw = str(book.local_path or "").strip()
        if not src_raw or not os.path.isfile(prepare_windows_io_path(src_raw)):
            failed += 1
            results.append(
                LocalOrganizeItemResult(
                    old_remote_id=book.remote_id,
                    new_remote_id=book.remote_id,
                    old_path=src_raw,
                    new_path="",
                    status="failed",
                    error="Файл не найден на диске",
                )
            )
            if progress_callback is not None:
                progress_callback(idx, total, book.title or book.remote_id)
            continue

        src_abs = os.path.abspath(src_raw)
        try:
            ensure_within_dir(root_dir, src_abs)
        except ValueError:
            failed += 1
            results.append(
                LocalOrganizeItemResult(
                    old_remote_id=book.remote_id,
                    new_remote_id=book.remote_id,
                    old_path=src_abs,
                    new_path="",
                    status="failed",
                    error="Файл находится вне папки библиотеки",
                )
            )
            if progress_callback is not None:
                progress_callback(idx, total, os.path.basename(src_abs))
            continue

        try:
            fresh_book = build_remote_book_from_local_file(
                source.source_id,
                src_abs,
                root_dir=root_dir,
                remote_id=book.remote_id,
                base_book=book,
            )
            ext = fresh_book.local_format or split_ebook_ext(os.path.basename(src_abs))[1].lstrip(".")
            target_path = build_book_target_path(
                fresh_book,
                root_dir,
                ext_or_format=ext,
                path_template=source.path_template,
                filename_mode=source.filename_mode,
                filename_tokens=filename_tokens,
                original_filename=os.path.basename(src_abs),
                app_filename_mode=app_filename_mode,
            )

            if os.path.abspath(src_abs) == os.path.abspath(target_path):
                already_in_place += 1
                books_to_upsert.append(fresh_book)
                results.append(
                    LocalOrganizeItemResult(
                        old_remote_id=book.remote_id,
                        new_remote_id=fresh_book.remote_id,
                        old_path=src_abs,
                        new_path=src_abs,
                        status="already_in_place",
                        book=fresh_book,
                    )
                )
            else:
                target_exists = os.path.exists(prepare_windows_io_path(target_path))
                same_inode = target_exists and _samefile_safe(src_abs, target_path)
                if target_exists and not same_inode:
                    target_path = resolve_non_colliding_path(target_path, root_dir)

                os.makedirs(prepare_windows_io_path(os.path.dirname(target_path)), exist_ok=True)
                shutil.move(prepare_windows_io_path(src_abs), prepare_windows_io_path(target_path))
                removed_dirs += _cleanup_empty_parent_dirs(os.path.dirname(src_abs), root_dir)

                new_book = build_remote_book_from_local_file(
                    source.source_id,
                    target_path,
                    root_dir=root_dir,
                    base_book=fresh_book,
                )
                if new_book.remote_id != book.remote_id:
                    old_ids_to_delete.append(book.remote_id)
                    if user_state is not None:
                        try:
                            user_state.migrate_book_key(
                                f"lib:{source.source_id}:{book.remote_id}",
                                f"lib:{source.source_id}:{new_book.remote_id}",
                            )
                        except Exception as exc:
                            logger.warning(
                                "Не удалось перенести ключ трекера %s -> %s: %s",
                                book.remote_id,
                                new_book.remote_id,
                                exc,
                            )
                books_to_upsert.append(new_book)
                moved += 1
                results.append(
                    LocalOrganizeItemResult(
                        old_remote_id=book.remote_id,
                        new_remote_id=new_book.remote_id,
                        old_path=src_abs,
                        new_path=target_path,
                        status="moved",
                        book=new_book,
                    )
                )
        except Exception as exc:
            failed += 1
            logger.warning("Ошибка упорядочивания файла %s: %s", src_abs, exc)
            results.append(
                LocalOrganizeItemResult(
                    old_remote_id=book.remote_id,
                    new_remote_id=book.remote_id,
                    old_path=src_abs,
                    new_path="",
                    status="failed",
                    error=str(exc),
                )
            )

        if progress_callback is not None:
            progress_callback(idx, total, os.path.basename(src_abs))

    if catalog_index is not None:
        new_rids = {b.remote_id for b in books_to_upsert}
        delete_only = [rid for rid in old_ids_to_delete if rid not in new_rids]
        if delete_only:
            catalog_index.delete_books(source.source_id, delete_only)
        if books_to_upsert:
            catalog_index.upsert_books(source.source_id, books_to_upsert, prune_missing=False)

    return LocalOrganizeSummary(
        total=total,
        moved=moved,
        already_in_place=already_in_place,
        skipped=skipped,
        failed=failed,
        removed_dirs=removed_dirs,
        items=tuple(results),
    )


@dataclass(frozen=True)
class LocalDeleteItemResult:
    """Результат удаления одной книги/статьи из локальной папки-библиотеки."""

    remote_id: str
    paths: tuple[str, ...] = ()
    removed_files: int = 0
    status: str = "deleted"  # deleted | failed
    error: str = ""


@dataclass(frozen=True)
class LocalDeleteSummary:
    """Сводка по операции удаления файлов локальной папки-библиотеки из БД и с диска."""

    total: int = 0
    deleted: int = 0
    failed: int = 0
    removed_files: int = 0
    removed_dirs: int = 0
    items: tuple[LocalDeleteItemResult, ...] = ()


def delete_local_folder_books(
    source: LibrarySourceConfig,
    books: Sequence[RemoteBook],
    *,
    catalog_index: Any = None,
    progress_callback: Callable[[int, int, str], None] | None = None,
    cancel_event=None,
) -> LocalDeleteSummary:
    """Безопасно удаляет выбранные файлы локальной папки с диска и их записи из каталога."""
    raw_root = str(source.custom_dir or "").strip()
    if not raw_root:
        raise OnlineLibraryError("Не указана локальная папка библиотеки.")
    root_dir = os.path.abspath(os.path.expanduser(raw_root))
    if not os.path.isdir(root_dir):
        raise OnlineLibraryError(f"Локальная папка не найдена: {root_dir}")
    real_root = os.path.realpath(root_dir)

    book_list = list(books or ())
    total = len(book_list)
    results: list[LocalDeleteItemResult] = []
    deleted = 0
    failed = 0
    removed_files_total = 0
    removed_dirs_total = 0
    deleted_remote_ids: list[str] = []

    for idx, book in enumerate(book_list, start=1):
        if cancel_event is not None and cancel_event.is_set():
            break

        raw_paths: list[str] = []
        seen_norm: set[str] = set()
        if book.local_path:
            p_str = str(book.local_path).strip()
            if p_str:
                norm_p = os.path.normcase(os.path.abspath(p_str))
                seen_norm.add(norm_p)
                raw_paths.append(p_str)
        for copy_meta in get_book_local_files(book, verify_exists=False).values():
            p_str = str(copy_meta.get("path") or "").strip()
            if not p_str:
                continue
            norm_p = os.path.normcase(os.path.abspath(p_str))
            if norm_p not in seen_norm:
                seen_norm.add(norm_p)
                raw_paths.append(p_str)

        validated_paths: list[str] = []
        item_error = ""
        for p_str in raw_paths:
            abs_p = os.path.abspath(p_str)
            io_p = prepare_windows_io_path(abs_p)
            if os.path.islink(io_p):
                item_error = "Символическая ссылка не может быть удалена"
                break
            try:
                ensure_within_dir(root_dir, abs_p)
                ensure_within_dir(real_root, os.path.realpath(abs_p))
            except ValueError:
                item_error = "Файл находится вне папки библиотеки"
                break
            validated_paths.append(abs_p)

        if item_error:
            failed += 1
            results.append(
                LocalDeleteItemResult(
                    remote_id=book.remote_id,
                    paths=tuple(raw_paths),
                    removed_files=0,
                    status="failed",
                    error=item_error,
                )
            )
            if progress_callback is not None:
                progress_callback(idx, total, book.title or book.remote_id)
            continue

        item_removed = 0
        try:
            for abs_p in validated_paths:
                io_p = prepare_windows_io_path(abs_p)
                if os.path.isfile(io_p):
                    os.remove(io_p)
                    item_removed += 1
                    removed_dirs_total += _cleanup_empty_parent_dirs(os.path.dirname(abs_p), root_dir)
                elif os.path.exists(io_p):
                    raise OSError(f"Путь не является файлом: {abs_p}")
        except OSError as exc:
            failed += 1
            logger.warning("Ошибка удаления файла книги %s: %s", book.remote_id, exc)
            results.append(
                LocalDeleteItemResult(
                    remote_id=book.remote_id,
                    paths=tuple(validated_paths),
                    removed_files=item_removed,
                    status="failed",
                    error=str(exc),
                )
            )
            removed_files_total += item_removed
            if progress_callback is not None:
                progress_callback(idx, total, book.title or book.remote_id)
            continue

        deleted += 1
        removed_files_total += item_removed
        deleted_remote_ids.append(book.remote_id)
        results.append(
            LocalDeleteItemResult(
                remote_id=book.remote_id,
                paths=tuple(validated_paths),
                removed_files=item_removed,
                status="deleted",
            )
        )
        if progress_callback is not None:
            progress_callback(idx, total, book.title or book.remote_id)

    if catalog_index is not None and deleted_remote_ids:
        catalog_index.delete_books(source.source_id, deleted_remote_ids)

    return LocalDeleteSummary(
        total=total,
        deleted=deleted,
        failed=failed,
        removed_files=removed_files_total,
        removed_dirs=removed_dirs_total,
        items=tuple(results),
    )


@register_provider
class LocalFolderLibraryProvider(OnlineLibraryProvider):
    """Провайдер локальной папки-библиотеки с инкрементальным сканированием книг и комиксов."""

    provider_type = PROVIDER_LOCAL_FOLDER

    def __init__(
        self,
        source: LibrarySourceConfig,
        credentials: OnlineLibraryCredentials | None = None,
        *,
        cached_books: Mapping[str, RemoteBook] | None = None,
    ) -> None:
        super().__init__(source=source, credentials=credentials)
        self._cached_books: dict[str, RemoteBook] = dict(cached_books or {})

    def set_cached_books(self, cached_books: Mapping[str, RemoteBook] | None) -> None:
        """Устанавливает кэш уже проиндексированных книг для инкрементального пересканирования."""
        self._cached_books = dict(cached_books or {})

    def _resolve_root_dir(self) -> str:
        raw = str(self.source.custom_dir or "").strip()
        if not raw:
            return ""
        return os.path.abspath(os.path.expanduser(raw))

    def check_session(self) -> tuple[bool, str]:
        """Проверяет доступность выбранной локальной папки и подсчитывает поддерживаемые файлы."""
        root_dir = self._resolve_root_dir()
        if not root_dir:
            return False, "Не указана локальная папка библиотеки."
        if not os.path.isdir(root_dir):
            return False, f"Папка не найдена: {root_dir}"
        if not os.access(root_dir, os.R_OK):
            return False, f"Нет прав на чтение папки: {root_dir}"

        allowed_media = set(self.source.include_media_types or (MEDIA_TYPE_TEXT, MEDIA_TYPE_COMIC))
        found_count = 0
        try:
            for cur_dir, dirnames, filenames in os.walk(root_dir, followlinks=False):
                dirnames[:] = [
                    d
                    for d in dirnames
                    if not _is_hidden_or_system_name(d)
                    and not os.path.islink(os.path.join(cur_dir, d))
                ]
                for fname in filenames:
                    if _is_hidden_or_system_name(fname):
                        continue
                    classified = classify_local_file_format(fname)
                    if classified is None:
                        continue
                    _fmt, mtype = classified
                    if mtype not in allowed_media:
                        continue
                    full_path = os.path.join(cur_dir, fname)
                    if os.path.islink(full_path):
                        continue
                    found_count += 1
        except OSError as exc:
            return False, f"Ошибка доступа к папке: {exc}"
        return True, f"{root_dir} ({found_count})"

    def sync_catalog(
        self,
        progress_callback: Callable[[int, int, str], None] | None = None,
        cancel_event=None,
    ) -> tuple[list[RemoteBook], SyncResult]:
        """Рекурсивно сканирует локальную папку с пропуском неизменившихся файлов по (size, mtime_ns)."""
        root_dir = self._resolve_root_dir()
        if not root_dir or not os.path.isdir(root_dir):
            raise OnlineLibraryError(f"Локальная папка не найдена: {root_dir or '—'}")

        allowed_media = set(self.source.include_media_types or (MEDIA_TYPE_TEXT, MEDIA_TYPE_COMIC))
        candidates: list[tuple[str, str, str, str]] = []  # (abs_path, rel_posix, fmt, media_type)
        skipped_media = 0

        for cur_dir, dirnames, filenames in os.walk(root_dir, followlinks=False):
            if cancel_event is not None and cancel_event.is_set():
                break
            dirnames[:] = sorted(
                d
                for d in dirnames
                if not _is_hidden_or_system_name(d)
                and not os.path.islink(os.path.join(cur_dir, d))
            )
            for fname in sorted(filenames):
                if _is_hidden_or_system_name(fname):
                    continue
                classified = classify_local_file_format(fname)
                if classified is None:
                    continue
                full_path = os.path.abspath(os.path.join(cur_dir, fname))
                if os.path.islink(full_path):
                    continue
                try:
                    ensure_within_dir(root_dir, full_path)
                except ValueError:
                    continue
                fmt, mtype = classified
                if mtype not in allowed_media:
                    skipped_media += 1
                    continue
                rel_posix = os.path.relpath(full_path, root_dir).replace("\\", "/")
                candidates.append((full_path, rel_posix, fmt, mtype))

        total = len(candidates)
        books: list[RemoteBook] = []
        now = time.time()
        cached = self._cached_books

        for idx, (abs_path, rel_posix, fmt, mtype) in enumerate(candidates, start=1):
            if cancel_event is not None and cancel_event.is_set():
                break
            try:
                st = os.stat(prepare_windows_io_path(abs_path))
                size_bytes = max(0, int(st.st_size))
                mtime_ns = max(0, int(st.st_mtime_ns))
            except OSError:
                continue

            prev = cached.get(rel_posix)
            if (
                prev is not None
                and prev.local_path == abs_path
                and prev.local_size == size_bytes
                and prev.local_mtime_ns == mtime_ns
                and prev.local_format == fmt
                and prev.media_type == mtype
            ):
                books.append(prev)
            else:
                books.append(
                    build_remote_book_from_local_file(
                        self.source.source_id,
                        abs_path,
                        root_dir=root_dir,
                        remote_id=rel_posix,
                        now=now,
                    )
                )

            if progress_callback is not None and (idx == 1 or idx == total or idx % 20 == 0):
                progress_callback(idx, total, os.path.basename(abs_path))

        result = SyncResult(
            source_id=self.source.source_id,
            total_remote=len(books),
            skipped_media=skipped_media,
            drm_only=0,
        )
        return books, result

    def download_book(
        self,
        book: RemoteBook,
        dest_path: str,
        *,
        preferred_formats: Sequence[str] | None = None,
        progress_callback: Callable[[int, int], None] | None = None,
        cancel_event=None,
    ) -> tuple[str, str]:
        """Локальные файлы уже находятся на диске; возвращает существующий путь без копирования."""
        if book.local_path and os.path.isfile(book.local_path):
            return book.local_path, book.local_format or (book.available_formats[0] if book.available_formats else "")
        raise OnlineLibraryError(f"Локальный файл не найден: {book.local_path or book.remote_id}")
