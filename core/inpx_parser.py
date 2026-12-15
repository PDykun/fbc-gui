"""Разбор записей INPX-архивов, поиск физических источников книг и извлечение превью."""

import os
import re
import zipfile

from core.fb2_processor import extract_cover_from_fb2, load_book_xml, parse_metadata
from core.logger import get_logger
from core.zip_security import (
    iter_zip_entry_lines_streaming,
    read_zip_entry_streaming,
)

logger = get_logger("inpx_library")

MAX_INPX_ENTRY_BYTES = 128 * 1024 * 1024  # 128 МБ лимит на один .inp-файл (защита от zip-bomb)
MAX_INPX_TOTAL_UNCOMPRESSED_BYTES = 1024 * 1024 * 1024  # 1 ГБ кумулятивный лимит на весь INPX-архив

# Каноническая схема MyHomeLib / Flibusta / Lib.rus.ec (14 колонок без structure.info)
DEFAULT_INP_FIELDS = (
    "AUTHOR",
    "GENRE",
    "TITLE",
    "SERIES",
    "SERNO",
    "FILE",
    "SIZE",
    "LIBID",
    "DEL",
    "EXT",
    "DATE",
    "LANG",
    "LIBRATE",
    "KEYWORDS",
)

_LANG_CODE_RE = re.compile(r"^[a-z]{2,3}(?:-[a-z0-9]{2,4})?$")


def _split_inpx_authors(raw_author):
    """Разбирает поле AUTHOR формата 'Фамилия,Имя,Отчество:Фамилия2,Имя2:' в список уникальных имён."""
    if not raw_author:
        return []
    authors = []
    seen = set()
    for chunk in str(raw_author).split(":"):
        parts = [p.strip() for p in chunk.split(",") if p.strip()]
        if parts:
            name = " ".join(parts)
            low = name.lower()
            if low not in seen:
                seen.add(low)
                authors.append(name)
    return authors


def _split_inpx_genres(raw_genres):
    """Разбирает 'sf_fantasy:prose:' в список уникальных кодов жанров в нижнем регистре."""
    if not raw_genres:
        return []
    out = []
    seen = set()
    for g in str(raw_genres).split(":"):
        code = g.strip().lower()
        if code and code not in seen:
            seen.add(code)
            out.append(code)
    return out


def _parse_serno_int(serno_str):
    s = str(serno_str or "").strip()
    if s.isdigit():
        return int(s)
    m = re.match(r"^(\d+)", s)
    return int(m.group(1)) if m else 999999


def _parse_int_clamped(val_str, min_val=0, max_val=None):
    s = str(val_str or "").strip()
    try:
        n = int(s)
    except (TypeError, ValueError):
        return min_val
    if n < min_val:
        return min_val
    if max_val is not None and n > max_val:
        return max_val
    return n


def _parse_size_int(size_str):
    return _parse_int_clamped(size_str, min_val=0)


def _read_zip_entry_text(zf, info, max_bytes=MAX_INPX_ENTRY_BYTES, budget=None):
    data = read_zip_entry_streaming(zf, info, max_bytes=max_bytes, budget=budget)
    return data.decode("utf-8", errors="replace")


def _iter_zip_entry_lines(zf, info, max_bytes=MAX_INPX_ENTRY_BYTES, budget=None):
    """Потоково читает строки из записи .inp чанками с контролем фактического размера и бюджета архива."""
    yield from iter_zip_entry_lines_streaming(zf, info, max_bytes=max_bytes, budget=budget)


def _parse_structure_info(zf, budget=None):
    for info in zf.infolist():
        if info.filename.lower() == "structure.info":
            text = _read_zip_entry_text(zf, info, max_bytes=65536, budget=budget).strip()
            if text:
                sep = ";" if ";" in text else ","
                cols = [c.strip().upper() for c in text.split(sep) if c.strip()]
                if cols:
                    return tuple(cols)
    return DEFAULT_INP_FIELDS


def _parse_collection_and_version(zf, budget=None):
    collection_name = ""
    version_str = ""
    for info in zf.infolist():
        low = info.filename.lower()
        if low == "collection.info":
            text = _read_zip_entry_text(zf, info, max_bytes=65536, budget=budget)
            lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
            if lines:
                collection_name = lines[0]
        elif low == "version.info":
            text = _read_zip_entry_text(zf, info, max_bytes=4096, budget=budget).strip()
            if text:
                version_str = text.splitlines()[0].strip()
    return collection_name, version_str


def _is_within_dir(root_real, candidate_path):
    """Проверяет, что реальный путь candidate_path находится внутри root_real (защита от path traversal)."""
    try:
        cand_real = os.path.realpath(candidate_path)
        return os.path.commonpath([root_real, cand_real]) == root_real
    except (ValueError, OSError):
        return False


def _get_zip_entry_lookup(zip_path, zip_cache=None):
    """Возвращает кортеж (exact_names_set, base_lower_to_name) для ZIP-архива с опциональным кэшем."""
    norm_key = os.path.normcase(os.path.abspath(zip_path))
    if isinstance(zip_cache, dict) and norm_key in zip_cache:
        return zip_cache[norm_key]
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            names = zf.namelist()
        exact = set(names)
        by_base_low = {}
        for name in names:
            low = os.path.basename(name.replace("\\", "/")).lower()
            by_base_low.setdefault(low, name)
        lookup = (exact, by_base_low)
    except (OSError, zipfile.BadZipFile) as e:
        logger.debug("Не удалось прочитать ZIP-архив библиотеки %s: %s", zip_path, e)
        lookup = (set(), {})
    if isinstance(zip_cache, dict):
        zip_cache[norm_key] = lookup
    return lookup


def _find_zip_entry_name(zip_path, file_stem, ext, zip_cache=None):
    """Возвращает точное имя записи внутри ZIP-архива (<file>.<ext> или совпадение без учёта регистра)."""
    target = f"{file_stem}.{ext}" if ext else file_stem
    exact, by_base_low = _get_zip_entry_lookup(zip_path, zip_cache=zip_cache)
    if target in exact:
        return target
    hit = by_base_low.get(target.lower())
    if hit:
        return hit
    if ext:
        return by_base_low.get(f"{file_stem.lower()}.{ext.lower()}")
    return None


def build_inpx_library_meta(book_row):
    """Формирует нормализованный словарь метаданных каталога из строки INPX."""
    if not isinstance(book_row, dict):
        return {}
    genres_raw = str(book_row.get("genres") or "").strip()
    genres = [g.strip().lower() for g in genres_raw.split(",") if g.strip()] if genres_raw else []
    series = str(book_row.get("series") or "").strip()
    serno = str(book_row.get("serno") or "").strip() if series else ""
    return {
        "author": str(book_row.get("author") or "").strip(),
        "title": str(book_row.get("title") or "").strip(),
        "series": series,
        "num": serno,
        "genres": genres,
        "lang": str(book_row.get("lang") or "").strip().lower(),
        "author_order": "last_first",
    }


def _build_inpx_search_roots(inpx_path, books_dir=""):
    """Возвращает упорядоченный список (base_dir, real_dir) для поиска архивов и файлов книг."""
    roots = []
    seen = set()
    raw_books = str(books_dir or "").strip()
    if raw_books:
        b_abs = os.path.abspath(os.path.expanduser(raw_books))
        if os.path.isdir(b_abs):
            seen.add(os.path.normcase(b_abs))
            roots.append((b_abs, os.path.realpath(b_abs)))
    if inpx_path:
        inpx_dir = os.path.dirname(os.path.abspath(inpx_path))
        if os.path.isdir(inpx_dir) and os.path.normcase(inpx_dir) not in seen:
            roots.append((inpx_dir, os.path.realpath(inpx_dir)))
    return roots


def resolve_book_source(inpx_path, book_row, zip_cache=None, books_dir=""):
    """
    Находит физический путь к книге из записи INPX:
    возвращает dict {'path', 'archive_entry', 'display_name', 'from_library', 'library_meta'} или None,
    если файл/архив не найден.
    """
    if not inpx_path or not isinstance(book_row, dict):
        return None
    search_roots = _build_inpx_search_roots(inpx_path, books_dir=books_dir)
    if not search_roots:
        return None

    file_stem = str(book_row.get("file") or "").strip()
    ext = str(book_row.get("ext") or "fb2").strip().lstrip(".") or "fb2"
    folder = str(book_row.get("folder") or "").strip().replace("\\", "/")
    inp_name = str(book_row.get("inp_name") or "").strip()
    if not file_stem:
        return None

    library_meta = build_inpx_library_meta(book_row)

    # 1. Кандидаты ZIP-архивов
    zip_names = []
    if folder:
        f_clean = folder.strip("/")
        f_low = f_clean.lower()
        if f_low.endswith(".zip"):
            zip_names.append(f_clean)
        elif f_low.endswith(".7z"):
            zip_names.append(f"{f_clean[:-3]}.zip")
        else:
            zip_names.append(f"{f_clean}.zip")
    if inp_name:
        inp_zip = f"{inp_name}.zip"
        if inp_zip not in zip_names:
            zip_names.append(inp_zip)

    search_subdirs = ("", "fb2", "arch", "archives", "books")
    checked_zips = set()
    for base_dir, root_real in search_roots:
        for zname in zip_names:
            for sub in search_subdirs:
                cand = os.path.join(base_dir, sub, zname) if sub else os.path.join(base_dir, zname)
                norm = os.path.normcase(os.path.abspath(cand))
                if norm in checked_zips:
                    continue
                checked_zips.add(norm)
                if os.path.isfile(cand) and _is_within_dir(root_real, cand):
                    entry = _find_zip_entry_name(cand, file_stem, ext, zip_cache=zip_cache)
                    if entry:
                        entry_name = os.path.basename(entry.replace("\\", "/"))
                        return {
                            "path": cand,
                            "archive_entry": entry,
                            "display_name": f"{os.path.basename(cand)} / {entry_name}",
                            "from_library": True,
                            "library_meta": library_meta,
                        }

    # 2. Распакованные файлы на диске
    filename = f"{file_stem}.{ext}"
    for base_dir, root_real in search_roots:
        plain_candidates = []
        if folder and not folder.lower().endswith(".zip"):
            plain_candidates.append(os.path.join(base_dir, folder.strip("/"), filename))
        if inp_name:
            plain_candidates.append(os.path.join(base_dir, inp_name, filename))
        plain_candidates.append(os.path.join(base_dir, filename))
        for sub in ("fb2", "books"):
            plain_candidates.append(os.path.join(base_dir, sub, filename))

        for cand in plain_candidates:
            if os.path.isfile(cand) and _is_within_dir(root_real, cand):
                return {
                    "path": cand,
                    "archive_entry": None,
                    "display_name": os.path.basename(cand),
                    "from_library": True,
                    "library_meta": library_meta,
                }

    return None


def resolve_book_sources(inpx_path, book_rows, books_dir=""):
    """Пакетно находит источники для списка книг INPX, переиспользуя индекс записей ZIP-архивов."""
    zip_cache = {}
    resolved = []
    missing = []
    for book in (book_rows or []):
        src = resolve_book_source(inpx_path, book, zip_cache=zip_cache, books_dir=books_dir)
        if src is not None:
            resolved.append(src)
        else:
            missing.append(
                (book.get("title") if isinstance(book, dict) else "")
                or (book.get("file") if isinstance(book, dict) else "")
                or "?"
            )
    return resolved, missing


def load_book_preview_details(inpx_path, book_row, books_dir=""):
    """Извлекает аннотацию, обложку и физический путь к файлу/архиву для панели предпросмотра библиотеки."""
    src = resolve_book_source(inpx_path, book_row, books_dir=books_dir)
    result = {
        "found": False,
        "path": "",
        "archive_entry": None,
        "archive_size": 0,
        "annotation": "",
        "cover_bytes": None,
        "cover_mime": None,
    }
    if not src:
        return result
    result["found"] = True
    result["path"] = src["path"]
    result["archive_entry"] = src["archive_entry"]
    try:
        result["archive_size"] = os.path.getsize(src["path"])
    except OSError:
        result["archive_size"] = 0

    ext = str(book_row.get("ext") or "").strip().lstrip(".").lower()
    src_name = str(src.get("archive_entry") or src.get("path") or "").lower()
    is_comic = ext in ("cbz", "cbr") or src_name.endswith((".cbz", ".cbr"))
    is_fb3 = ext == "fb3" or src_name.endswith(".fb3")

    try:
        if is_comic:
            from core.comic_importer import MAX_COMIC_ARCHIVE_TOTAL_BYTES, inspect_comic

            if src["archive_entry"] is None:
                info = inspect_comic(src["path"])
            else:
                import tempfile

                comic_ext = ".cbr" if src_name.endswith(".cbr") else ".cbz"
                tmp_path = None
                try:
                    with zipfile.ZipFile(src["path"], "r") as zf:
                        raw_comic = read_zip_entry_streaming(
                            zf,
                            zf.getinfo(src["archive_entry"]),
                            max_bytes=MAX_COMIC_ARCHIVE_TOTAL_BYTES,
                        )
                    fd, tmp_path = tempfile.mkstemp(prefix="fbc_inpx_comic_", suffix=comic_ext)
                    os.close(fd)
                    with open(tmp_path, "wb") as fh:
                        fh.write(raw_comic)
                    info = inspect_comic(tmp_path)
                finally:
                    if tmp_path and os.path.exists(tmp_path):
                        try:
                            os.remove(tmp_path)
                        except OSError:
                            pass
            meta = info.get("meta") or {}
            result["annotation"] = (meta.get("annotation") or "").strip()
            result["cover_bytes"] = info.get("cover_bytes")
            result["cover_mime"] = info.get("cover_mime")
        elif is_fb3:
            from core.epub_xml_utils import _MAX_TOTAL_UNCOMPRESSED_BYTES
            from core.fb3_importer import extract_fb3_metadata_and_cover

            if src["archive_entry"] is None:
                meta, cover_bytes, cover_mime = extract_fb3_metadata_and_cover(src["path"])
            else:
                with zipfile.ZipFile(src["path"], "r") as zf:
                    raw_fb3 = read_zip_entry_streaming(
                        zf,
                        zf.getinfo(src["archive_entry"]),
                        max_bytes=_MAX_TOTAL_UNCOMPRESSED_BYTES,
                    )
                meta, cover_bytes, cover_mime = extract_fb3_metadata_and_cover(
                    raw_fb3, source_name=src["archive_entry"]
                )
            result["annotation"] = (meta.get("annotation") or "").strip()
            result["cover_bytes"] = cover_bytes
            result["cover_mime"] = cover_mime
        else:
            xml_bytes = load_book_xml(src["path"], src["archive_entry"])
            if xml_bytes:
                meta = parse_metadata(xml_bytes)
                result["annotation"] = (meta.get("annotation") or "").strip()
                cover_bytes, cover_mime = extract_cover_from_fb2(xml_bytes)
                result["cover_bytes"] = cover_bytes
                result["cover_mime"] = cover_mime
    except Exception as e:
        logger.debug("Не удалось извлечь аннотацию/обложку для %s: %s", src.get("display_name"), e)
    return result
