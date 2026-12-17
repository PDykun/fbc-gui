"""Чтение и кэширование аннотаций, отзывов читателей и сборников FLibrary."""

from __future__ import annotations

import json
import os
import re
import threading
import xml.etree.ElementTree as ET
import zipfile
from collections import OrderedDict
from typing import Any

from core.flibrary import sevenzip
from core.flibrary.sevenzip import SevenZipNotFoundError
from core.flibrary.sources import _is_within_dir, resolve_flibrary_extra_sources
from core.fs_utils import prepare_windows_io_path
from core.logger import get_logger
from core.online_libraries.models import (
    FLIBRARY_EXTRA_ANNOTATIONS,
    FLIBRARY_EXTRA_REVIEWS_DIR,
)
from core.zip_security import (
    DEFAULT_MAX_ZIP_ENTRIES,
    read_zip_entry_streaming,
    validate_zip_entries_count,
)

logger = get_logger("flibrary_7z")

MAX_ANNOTATIONS_XML_BYTES = 16 * 1024 * 1024  # 16 МБ на один XML-файл папки аннотаций
MAX_REVIEWS_ADDITIONAL_BYTES = 128 * 1024 * 1024  # 128 МБ на JSON-сводку отзывов
MAX_BOOK_REVIEWS_JSON_BYTES = 8 * 1024 * 1024  # 8 МБ на JSON-файл отзывов одной книги
MAX_COMPILATIONS_JSON_BYTES = 128 * 1024 * 1024  # 128 МБ на JSON сборников

_ANNOTATIONS_CACHE_MAX_FOLDERS = 8
_ANNOTATIONS_CACHE_LOCK = threading.Lock()
_ANNOTATIONS_FOLDER_CACHE: OrderedDict[tuple[str, float, str], dict[str, str]] = OrderedDict()

_REVIEWS_CACHE_MAX = 4
_REVIEWS_ENTRY_INDEX_MAX = 256
_REVIEWS_CACHE_LOCK = threading.Lock()
_REVIEWS_ADDITIONAL_CACHE: OrderedDict[tuple[str, float], dict[tuple[str, str], tuple[float, int]]] = OrderedDict()
_REVIEWS_ENTRY_INDEX_CACHE: OrderedDict[tuple[str, float], dict[tuple[str, str], str]] = OrderedDict()
_REVIEWS_ARCHIVE_RE = re.compile(r"^\d{6}\.(?:7z|zip)$", re.IGNORECASE)


def clear_flibrary_annotations_cache() -> None:
    """Очищает LRU-кэш распакованных XML-папок аннотаций FLibrary."""
    with _ANNOTATIONS_CACHE_LOCK:
        _ANNOTATIONS_FOLDER_CACHE.clear()


def _local_xml_tag(tag: str) -> str:
    if "}" in tag:
        return tag.rsplit("}", 1)[-1].lower()
    return tag.lower()


def _parse_annotations_folder_xml(xml_bytes: bytes) -> dict[str, str]:
    """Парсит XML одной папки из ``annotations.7z`` / ``annotations.zip`` в словарь ``{name_low: annotation}``."""
    if not xml_bytes:
        return {}
    from core.epub_xml_utils import EpubError, _safe_parse_xml

    root = None
    try:
        root = _safe_parse_xml(xml_bytes)
    except (ET.ParseError, EpubError, ValueError):
        return {}
    if root is None:
        return {}

    mapping: dict[str, str] = {}
    for elem in root.iter():
        if _local_xml_tag(elem.tag) != "file":
            continue
        raw_name = str(elem.attrib.get("name") or "").strip()
        if not raw_name:
            continue
        p_nodes = [ch for ch in list(elem) if _local_xml_tag(ch.tag) == "p"]
        if p_nodes:
            parts = []
            for p_el in p_nodes:
                txt = " ".join("".join(p_el.itertext()).split())
                if txt:
                    parts.append(txt)
            annotation = "\n\n".join(parts)
        else:
            raw_text = "".join(elem.itertext()).strip()
            lines = [" ".join(line.split()) for line in raw_text.splitlines()]
            annotation = "\n".join(line for line in lines if line)
        if not annotation:
            continue
        low_name = raw_name.lower()
        mapping[low_name] = annotation
        stem_low = os.path.splitext(low_name)[0]
        if stem_low and stem_low not in mapping:
            mapping[stem_low] = annotation
    return mapping


def _extract_annotations_folder_xml(
    ann_archive_path: str,
    archive_stem: str,
    *,
    seven_zip_path: str = "",
    cancel_event=None,
) -> bytes:
    if not ann_archive_path or not archive_stem:
        return b""
    io_path = prepare_windows_io_path(ann_archive_path)
    if not os.path.isfile(io_path):
        return b""

    candidates = (
        f"{archive_stem}.7z",
        f"{archive_stem}.zip",
        f"{archive_stem}.xml",
        archive_stem,
        f"{archive_stem}.7z.xml",
        f"{archive_stem}.zip.xml",
    )
    cand_low = {c.lower() for c in candidates}

    if zipfile.is_zipfile(io_path):
        try:
            with zipfile.ZipFile(io_path, "r") as zf:
                infos = validate_zip_entries_count(zf, max_entries=DEFAULT_MAX_ZIP_ENTRIES * 8)
                target_info = None
                for info in infos:
                    if info.is_dir():
                        continue
                    norm = info.filename.replace("\\", "/").lstrip("/")
                    base_low = os.path.basename(norm).lower()
                    if norm.lower() in cand_low or base_low in cand_low:
                        target_info = info
                        break
                if target_info is None:
                    return b""
                return read_zip_entry_streaming(zf, target_info, max_bytes=MAX_ANNOTATIONS_XML_BYTES)
        except Exception as exc:
            logger.debug("Не удалось прочитать папку аннотаций %s из %s: %s", archive_stem, ann_archive_path, exc)
            return b""

    # .7z архив аннотаций
    for entry_name in (f"{archive_stem}.7z", f"{archive_stem}.zip", f"{archive_stem}.xml", archive_stem):
        if cancel_event is not None and cancel_event.is_set():
            return b""
        try:
            data = sevenzip.extract_entry_from_7z(
                ann_archive_path,
                entry_name,
                seven_zip_path=seven_zip_path,
                max_bytes=MAX_ANNOTATIONS_XML_BYTES,
                cancel_event=cancel_event,
            )
            if data:
                return data
        except SevenZipNotFoundError:
            return b""
        except Exception:
            continue
    return b""


def read_flibrary_annotation(
    inpx_path: str,
    archive_stem: str,
    book_stem: str,
    *,
    ext: str = "fb2",
    books_dir: str = "",
    seven_zip_path: str = "",
    extra_sources: dict[str, str] | None = None,
    extra_sources_disabled: tuple[str, ...] | list[str] | set[str] | None = None,
    cancel_event=None,
) -> str:
    """Читает аннотацию книги из ``annotations.7z`` / ``annotations.zip`` (с LRU-кэшем по папке)."""
    if not archive_stem or not book_stem:
        return ""
    extras = resolve_flibrary_extra_sources(
        inpx_path,
        books_dir=books_dir,
        extra_sources=extra_sources,
        extra_sources_disabled=extra_sources_disabled,
    )
    ann_info = extras.get(FLIBRARY_EXTRA_ANNOTATIONS)
    if ann_info is None or not ann_info.exists or not ann_info.path:
        return ""

    ann_path = ann_info.path
    try:
        mtime = os.path.getmtime(prepare_windows_io_path(ann_path))
    except OSError:
        return ""

    cache_key = (os.path.normcase(os.path.abspath(ann_path)), mtime, archive_stem.lower())
    with _ANNOTATIONS_CACHE_LOCK:
        cached = _ANNOTATIONS_FOLDER_CACHE.get(cache_key)
        if cached is not None:
            _ANNOTATIONS_FOLDER_CACHE.move_to_end(cache_key)

    if cached is None:
        xml_bytes = _extract_annotations_folder_xml(
            ann_path,
            archive_stem,
            seven_zip_path=seven_zip_path,
            cancel_event=cancel_event,
        )
        cached = _parse_annotations_folder_xml(xml_bytes) if xml_bytes else {}
        with _ANNOTATIONS_CACHE_LOCK:
            _ANNOTATIONS_FOLDER_CACHE[cache_key] = cached
            _ANNOTATIONS_FOLDER_CACHE.move_to_end(cache_key)
            while len(_ANNOTATIONS_FOLDER_CACHE) > _ANNOTATIONS_CACHE_MAX_FOLDERS:
                _ANNOTATIONS_FOLDER_CACHE.popitem(last=False)

    if not cached:
        return ""
    clean_ext = str(ext or "fb2").strip().lstrip(".").lower() or "fb2"
    return cached.get(f"{book_stem}.{clean_ext}".lower()) or cached.get(book_stem.lower()) or ""


def clear_flibrary_reviews_cache() -> None:
    """Очищает LRU-кэши сводок и индексов помесячных архивов отзывов FLibrary."""
    with _REVIEWS_CACHE_LOCK:
        _REVIEWS_ADDITIONAL_CACHE.clear()
        _REVIEWS_ENTRY_INDEX_CACHE.clear()


def _parse_reviews_additional_json(json_bytes: bytes) -> dict[tuple[str, str], tuple[float, int]]:
    """Парсит ``reviews/additional.zip`` (books.json) в словарь ``{(folder_low, file_low): (sum, count)}``."""
    if not json_bytes:
        return {}
    try:
        payload = json.loads(json_bytes.decode("utf-8", errors="replace"))
    except (ValueError, TypeError):
        return {}
    if not isinstance(payload, list):
        return {}
    mapping: dict[tuple[str, str], tuple[float, int]] = {}
    for item in payload:
        if not isinstance(item, dict):
            continue
        folder = str(item.get("folder") or "").strip().replace("\\", "/").strip("/").lower()
        file_name = str(item.get("file") or "").strip().replace("\\", "/").lstrip("/").lower()
        if not folder or not file_name:
            continue
        try:
            cnt = int(item.get("count") or 0)
            total_sum = float(item.get("sum") or 0.0)
        except (TypeError, ValueError):
            continue
        if cnt <= 0:
            continue
        val = (total_sum, cnt)
        mapping[(folder, file_name)] = val
        for suffix in (".7z", ".zip"):
            if folder.endswith(suffix):
                stem_key = (folder[: -len(suffix)], file_name)
                if stem_key not in mapping:
                    mapping[stem_key] = val
                break
    return mapping


def _load_reviews_additional_map(reviews_dir: str) -> dict[tuple[str, str], tuple[float, int]]:
    if not reviews_dir:
        return {}
    dir_abs = os.path.abspath(reviews_dir)
    zip_path = os.path.join(dir_abs, "additional.zip")
    io_zip = prepare_windows_io_path(zip_path)
    if not os.path.isfile(io_zip) or not _is_within_dir(os.path.realpath(dir_abs), zip_path):
        return {}
    try:
        mtime = os.path.getmtime(io_zip)
    except OSError:
        return {}

    cache_key = (os.path.normcase(zip_path), mtime)
    with _REVIEWS_CACHE_LOCK:
        cached = _REVIEWS_ADDITIONAL_CACHE.get(cache_key)
        if cached is not None:
            _REVIEWS_ADDITIONAL_CACHE.move_to_end(cache_key)
            return cached

    raw_json = b""
    if zipfile.is_zipfile(io_zip):
        try:
            with zipfile.ZipFile(io_zip, "r") as zf:
                infos = validate_zip_entries_count(zf, max_entries=DEFAULT_MAX_ZIP_ENTRIES)
                target_info = None
                for info in infos:
                    if info.is_dir():
                        continue
                    base_low = os.path.basename(info.filename.replace("\\", "/")).lower()
                    if base_low == "books.json":
                        target_info = info
                        break
                    if target_info is None and base_low.endswith(".json"):
                        target_info = info
                if target_info is not None:
                    raw_json = read_zip_entry_streaming(zf, target_info, max_bytes=MAX_REVIEWS_ADDITIONAL_BYTES)
        except Exception as exc:
            logger.debug("Не удалось прочитать %s: %s", zip_path, exc)
            raw_json = b""

    parsed = _parse_reviews_additional_json(raw_json) if raw_json else {}
    with _REVIEWS_CACHE_LOCK:
        _REVIEWS_ADDITIONAL_CACHE[cache_key] = parsed
        _REVIEWS_ADDITIONAL_CACHE.move_to_end(cache_key)
        while len(_REVIEWS_ADDITIONAL_CACHE) > _REVIEWS_CACHE_MAX:
            _REVIEWS_ADDITIONAL_CACHE.popitem(last=False)
    return parsed


def read_flibrary_review_summary(
    inpx_path: str,
    archive_stem: str,
    book_stem: str,
    *,
    ext: str = "fb2",
    folder: str = "",
    books_dir: str = "",
    extra_sources: dict[str, str] | None = None,
    extra_sources_disabled: tuple[str, ...] | list[str] | set[str] | None = None,
) -> dict[str, Any] | None:
    """Возвращает сводку читательских оценок ``{sum, count, average}`` из ``reviews/additional.zip``."""
    if not book_stem:
        return None
    extras = resolve_flibrary_extra_sources(
        inpx_path,
        books_dir=books_dir,
        extra_sources=extra_sources,
        extra_sources_disabled=extra_sources_disabled,
    )
    rev_info = extras.get(FLIBRARY_EXTRA_REVIEWS_DIR)
    if rev_info is None or not rev_info.exists or not rev_info.path:
        return None

    mapping = _load_reviews_additional_map(rev_info.path)
    if not mapping:
        return None

    clean_ext = str(ext or "fb2").strip().lstrip(".").lower() or "fb2"
    file_candidates = [f"{book_stem}.{clean_ext}".lower(), book_stem.lower()]
    folder_candidates: list[str] = []
    raw_folder = str(folder or "").strip().replace("\\", "/").strip("/").lower()
    if raw_folder:
        folder_candidates.append(raw_folder)
    if archive_stem:
        stem_low = archive_stem.strip().lower()
        for cand in (f"{stem_low}.7z", f"{stem_low}.zip", stem_low):
            if cand not in folder_candidates:
                folder_candidates.append(cand)

    for f_key in folder_candidates:
        for name_key in file_candidates:
            hit = mapping.get((f_key, name_key))
            if hit is not None and hit[1] > 0:
                total_sum, cnt = hit
                return {
                    "sum": total_sum,
                    "count": cnt,
                    "average": round(total_sum / cnt, 2),
                }
    return None


def list_flibrary_review_archives(reviews_dir: str) -> list[str]:
    """Возвращает отсортированный по убыванию (новые первыми) список помесячных архивов ``YYYYMM.7z`` / ``.zip``."""
    if not reviews_dir:
        return []
    dir_abs = os.path.abspath(reviews_dir)
    io_dir = prepare_windows_io_path(dir_abs)
    if not os.path.isdir(io_dir):
        return []
    root_real = os.path.realpath(dir_abs)
    found: list[tuple[str, int, str]] = []
    try:
        names = os.listdir(io_dir)
    except OSError:
        return []
    for name in names:
        if not _REVIEWS_ARCHIVE_RE.match(name):
            continue
        cand = os.path.join(dir_abs, name)
        if os.path.isfile(prepare_windows_io_path(cand)) and _is_within_dir(root_real, cand):
            ext_prio = 0 if name.lower().endswith(".7z") else 1
            found.append((name[:6], ext_prio, os.path.abspath(cand)))
    found.sort(key=lambda item: (item[0], -item[1]), reverse=True)
    return [item[2] for item in found]


def _get_review_archive_entry_map(
    archive_path: str,
    *,
    seven_zip_path: str = "",
) -> dict[tuple[str, str], str]:
    """Возвращает кэшированную карту записей ``{(folder_low, file_low): entry_name}`` для архива ``YYYYMM.*``."""
    io_path = prepare_windows_io_path(archive_path)
    try:
        mtime = os.path.getmtime(io_path)
    except OSError:
        return {}

    cache_key = (os.path.normcase(os.path.abspath(archive_path)), mtime)
    with _REVIEWS_CACHE_LOCK:
        cached = _REVIEWS_ENTRY_INDEX_CACHE.get(cache_key)
        if cached is not None:
            _REVIEWS_ENTRY_INDEX_CACHE.move_to_end(cache_key)
            return cached

    raw_entries: list[str] = []
    is_zip = zipfile.is_zipfile(io_path)
    if is_zip:
        try:
            with zipfile.ZipFile(io_path, "r") as zf:
                infos = validate_zip_entries_count(zf, max_entries=DEFAULT_MAX_ZIP_ENTRIES * 16)
                raw_entries = [info.filename for info in infos if not info.is_dir()]
        except Exception as exc:
            logger.debug("Не удалось прочитать список отзывов из %s: %s", archive_path, exc)
            raw_entries = []
    else:
        raw_entries = sevenzip.list_7z_entries(archive_path, seven_zip_path=seven_zip_path)

    mapping: dict[tuple[str, str], str] = {}
    for raw_entry in raw_entries:
        norm = str(raw_entry or "").replace("\\", "/").lstrip("/")
        base = os.path.basename(norm)
        if "#" not in base:
            continue
        folder_part, file_part = base.split("#", 1)
        f_low = folder_part.strip().lower()
        n_low = file_part.strip().lower()
        if not f_low or not n_low:
            continue
        mapping[(f_low, n_low)] = raw_entry
        for suffix in (".7z", ".zip"):
            if f_low.endswith(suffix):
                stem_key = (f_low[: -len(suffix)], n_low)
                if stem_key not in mapping:
                    mapping[stem_key] = raw_entry
                break

    if is_zip or raw_entries or sevenzip.find_7z_executable(seven_zip_path):
        with _REVIEWS_CACHE_LOCK:
            _REVIEWS_ENTRY_INDEX_CACHE[cache_key] = mapping
            _REVIEWS_ENTRY_INDEX_CACHE.move_to_end(cache_key)
            while len(_REVIEWS_ENTRY_INDEX_CACHE) > _REVIEWS_ENTRY_INDEX_MAX:
                _REVIEWS_ENTRY_INDEX_CACHE.popitem(last=False)
    return mapping


def _parse_book_reviews_json(json_bytes: bytes) -> list[dict[str, str]]:
    """Парсит JSON-файл отзывов одной книги ``[{name, time, text}]``."""
    if not json_bytes:
        return []
    try:
        payload = json.loads(json_bytes.decode("utf-8", errors="replace"))
    except (ValueError, TypeError):
        return []
    if not isinstance(payload, list):
        return []
    reviews: list[dict[str, str]] = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        reviews.append(
            {
                "name": str(item.get("name") or "").strip(),
                "time": str(item.get("time") or "").strip(),
                "text": text,
            }
        )
    return reviews


def read_flibrary_book_reviews(
    inpx_path: str,
    archive_stem: str,
    book_stem: str,
    *,
    ext: str = "fb2",
    folder: str = "",
    books_dir: str = "",
    seven_zip_path: str = "",
    extra_sources: dict[str, str] | None = None,
    extra_sources_disabled: tuple[str, ...] | list[str] | set[str] | None = None,
    cancel_event=None,
) -> list[dict[str, str]]:
    """Читает полные тексты читательских отзывов из помесячных архивов ``reviews/YYYYMM.7z`` / ``.zip``."""
    if not book_stem:
        return []
    extras = resolve_flibrary_extra_sources(
        inpx_path,
        books_dir=books_dir,
        extra_sources=extra_sources,
        extra_sources_disabled=extra_sources_disabled,
    )
    rev_info = extras.get(FLIBRARY_EXTRA_REVIEWS_DIR)
    if rev_info is None or not rev_info.exists or not rev_info.path:
        return []

    archives = list_flibrary_review_archives(rev_info.path)
    if not archives:
        return []

    clean_ext = str(ext or "fb2").strip().lstrip(".").lower() or "fb2"
    file_candidates = [f"{book_stem}.{clean_ext}".lower(), book_stem.lower()]
    folder_candidates: list[str] = []
    raw_folder = str(folder or "").strip().replace("\\", "/").strip("/").lower()
    if raw_folder:
        folder_candidates.append(raw_folder)
    if archive_stem:
        stem_low = archive_stem.strip().lower()
        for cand in (f"{stem_low}.7z", f"{stem_low}.zip", stem_low):
            if cand not in folder_candidates:
                folder_candidates.append(cand)

    reviews: list[dict[str, str]] = []
    for archive_path in archives:
        if cancel_event is not None and cancel_event.is_set():
            break
        entry_map = _get_review_archive_entry_map(archive_path, seven_zip_path=seven_zip_path)
        if not entry_map:
            continue
        matched_entry = ""
        for f_key in folder_candidates:
            for name_key in file_candidates:
                hit = entry_map.get((f_key, name_key))
                if hit:
                    matched_entry = hit
                    break
            if matched_entry:
                break
        if not matched_entry:
            continue

        raw_json = b""
        io_arch = prepare_windows_io_path(archive_path)
        if zipfile.is_zipfile(io_arch):
            try:
                with zipfile.ZipFile(io_arch, "r") as zf:
                    info = zf.getinfo(matched_entry)
                    raw_json = read_zip_entry_streaming(zf, info, max_bytes=MAX_BOOK_REVIEWS_JSON_BYTES)
            except Exception as exc:
                logger.debug("Не удалось прочитать отзыв %s из %s: %s", matched_entry, archive_path, exc)
                raw_json = b""
        else:
            try:
                raw_json = sevenzip.extract_entry_from_7z(
                    archive_path,
                    matched_entry,
                    seven_zip_path=seven_zip_path,
                    max_bytes=MAX_BOOK_REVIEWS_JSON_BYTES,
                    cancel_event=cancel_event,
                )
            except SevenZipNotFoundError:
                break
            except Exception as exc:
                logger.debug("Не удалось извлечь отзыв %s из %s: %s", matched_entry, archive_path, exc)
                raw_json = b""
        if raw_json:
            reviews.extend(_parse_book_reviews_json(raw_json))
    return reviews


def read_flibrary_compilations(
    compilations_path: str,
    *,
    seven_zip_path: str = "",
    cancel_event=None,
) -> list[dict[str, Any]]:
    """Читает и валидирует список сборников FLibrary из ``compilations.zip`` или ``compilations.7z``."""
    if not compilations_path:
        return []
    abs_path = os.path.abspath(os.path.expanduser(str(compilations_path).strip()))
    io_path = prepare_windows_io_path(abs_path)
    if not os.path.isfile(io_path):
        return []

    raw_json = b""
    if zipfile.is_zipfile(io_path):
        try:
            with zipfile.ZipFile(io_path, "r") as zf:
                infos = validate_zip_entries_count(zf, max_entries=DEFAULT_MAX_ZIP_ENTRIES)
                target_info = None
                for info in infos:
                    if info.is_dir():
                        continue
                    base_low = os.path.basename(info.filename.replace("\\", "/")).lower()
                    if base_low == "compilations.json":
                        target_info = info
                        break
                    if target_info is None and base_low.endswith(".json"):
                        target_info = info
                if target_info is not None:
                    raw_json = read_zip_entry_streaming(zf, target_info, max_bytes=MAX_COMPILATIONS_JSON_BYTES)
        except Exception as exc:
            logger.debug("Не удалось прочитать ZIP сборников %s: %s", abs_path, exc)
            return []
    else:
        try:
            raw_json = sevenzip.extract_entry_from_7z(
                abs_path,
                "compilations.json",
                seven_zip_path=seven_zip_path,
                max_bytes=MAX_COMPILATIONS_JSON_BYTES,
                cancel_event=cancel_event,
            )
        except SevenZipNotFoundError:
            return []
        except Exception:
            raw_json = b""
        if not raw_json:
            entries = sevenzip.list_7z_entries(abs_path, seven_zip_path=seven_zip_path)
            json_entry = next((e for e in entries if e.lower().endswith(".json")), "")
            if json_entry:
                try:
                    raw_json = sevenzip.extract_entry_from_7z(
                        abs_path,
                        json_entry,
                        seven_zip_path=seven_zip_path,
                        max_bytes=MAX_COMPILATIONS_JSON_BYTES,
                        cancel_event=cancel_event,
                    )
                except Exception as exc:
                    logger.debug("Не удалось прочитать 7z сборников %s (%s): %s", abs_path, json_entry, exc)
                    return []

    if not raw_json:
        return []
    try:
        payload = json.loads(raw_json.decode("utf-8", errors="replace"))
    except (ValueError, TypeError):
        return []
    if not isinstance(payload, list):
        return []

    compilations: list[dict[str, Any]] = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        c_folder = str(item.get("folder") or "").strip().replace("\\", "/").strip("/")
        c_file = str(item.get("file") or "").strip().replace("\\", "/").lstrip("/")
        raw_parts = item.get("compilation")
        if not c_folder or not c_file or not isinstance(raw_parts, list):
            continue
        parts: list[dict[str, Any]] = []
        for idx, p in enumerate(raw_parts):
            if not isinstance(p, dict):
                continue
            p_folder = str(p.get("folder") or "").strip().replace("\\", "/").strip("/")
            p_file = str(p.get("file") or "").strip().replace("\\", "/").lstrip("/")
            if not p_folder or not p_file:
                continue
            try:
                part_no = int(p.get("part", idx))
            except (TypeError, ValueError):
                part_no = idx
            parts.append({"part": part_no, "folder": p_folder, "file": p_file})
        if not parts:
            continue
        parts.sort(key=lambda x: x["part"])
        compilations.append(
            {
                "folder": c_folder,
                "file": c_file,
                "covered": bool(item.get("covered", False)),
                "parts": parts,
            }
        )
    return compilations
