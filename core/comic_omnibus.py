"""Объединение нескольких выпусков комиксов (.cbz / .cbr / .pdf) в один том (Comic Omnibus) без PyQt6."""

from __future__ import annotations

import os
import shutil
import tempfile
import zipfile
from collections.abc import Mapping, Sequence
from typing import Any

from core.comic_converter import (
    _COMIC_EPUB_FORMATS,
    convert_comic_file,
    resolve_comic_rtl,
)
from core.comic_importer import (
    MAX_COMIC_ARCHIVE_TOTAL_BYTES,
    MAX_COMIC_COVER_BYTES,
    MAX_COMIC_XML_BYTES,
    _list_comic_image_entries,
    _select_comic_info_entry,
    build_comic_info_xml,
    parse_comic_info_xml,
)
from core.fb2.common import ConversionCancelledError
from core.fb2_genres import normalize_genre_list
from core.fs_utils import atomic_replace
from core.logger import get_logger
from core.zip_security import ZipReadBudget, read_zip_entry_streaming, validate_zip_entries_count

logger = get_logger("comic_omnibus")


def _detect_omnibus_output_format(out_path: str) -> str:
    low = str(out_path or "").strip().lower()
    if low.endswith(".kepub.epub"):
        return "kepub3"
    if low.endswith(".epub"):
        return "epub3"
    if low.endswith(".pdf"):
        return "pdf"
    return "cbz"


def _build_omnibus_meta(
    items: Sequence[Mapping[str, Any]],
    issue_titles: Sequence[str],
    *,
    default_omnibus_suffix: str,
    default_collection_title: str,
) -> dict[str, Any]:
    """Собирает объединённые метаданные для комикс-омнибуса из метаданных исходных выпусков."""
    first_meta = dict((items[0].get("meta") or {}) if items else {})
    series_vals = [str((it.get("meta") or {}).get("series") or "").strip() for it in items]
    common_series = series_vals[0] if series_vals and series_vals[0] and len(set(series_vals)) == 1 else ""

    if common_series:
        title = f"{common_series} ({default_omnibus_suffix})"
    else:
        first_title = str(first_meta.get("title") or "").strip()
        title = f"{first_title} ({default_omnibus_suffix})" if first_title else default_collection_title

    genres: list[str] = []
    for it in items:
        genres.extend(normalize_genre_list((it.get("meta") or {}).get("genres")))
    genres = normalize_genre_list(genres)

    toc_lines = [f"{idx}. {t}" for idx, t in enumerate(issue_titles, start=1)]
    annotation = "\n".join(toc_lines)

    return {
        "title": title,
        "series": common_series or str(first_meta.get("series") or "").strip(),
        "num": "",
        "first": str(first_meta.get("first") or "").strip(),
        "mid": str(first_meta.get("mid") or "").strip(),
        "last": str(first_meta.get("last") or "").strip(),
        "translator_first": str(first_meta.get("translator_first") or "").strip(),
        "translator_middle": str(first_meta.get("translator_middle") or "").strip(),
        "translator_last": str(first_meta.get("translator_last") or "").strip(),
        "publisher": str(first_meta.get("publisher") or "").strip(),
        "lang": str(first_meta.get("lang") or "ru").strip().lower() or "ru",
        "genres": genres,
        "annotation": annotation,
    }


def _resolve_issue_title(item: Mapping[str, Any], idx: int, default_book_prefix: str) -> str:
    meta = item.get("meta") or {}
    title = str(meta.get("title") or "").strip()
    num = str(meta.get("num") or "").strip()
    if title:
        if num and num not in title:
            return f"#{num} — {title}"
        return title
    src_path = str(item.get("path") or "")
    stem = os.path.splitext(os.path.basename(src_path))[0].strip() if src_path else ""
    return stem or f"{default_book_prefix} {idx}"


def _build_omnibus_cbz_archive(
    items: Sequence[Mapping[str, Any]],
    target_cbz: str,
    *,
    default_omnibus_suffix: str,
    default_collection_title: str,
    default_book_prefix: str,
    cancel_event=None,
) -> tuple[dict[str, Any], list[tuple[int, str]], int, str]:
    """Склеивает 2+ комиксов (.cbz / .cbr) в один атомарный .cbz с оглавлением в ComicInfo.xml."""
    temp_cbr_files: list[str] = []
    issue_titles: list[str] = []
    chapter_bookmarks: list[tuple[int, str]] = []
    total_pages = 0
    any_rtl = False
    manga_tag = ""

    target_dir = os.path.dirname(os.path.abspath(target_cbz)) or "."
    os.makedirs(target_dir, exist_ok=True)
    fd_tmp, tmp_cbz = tempfile.mkstemp(prefix=".fbc_comic_omni_", suffix=".cbz", dir=target_dir)
    os.close(fd_tmp)

    try:
        max_entry = MAX_COMIC_COVER_BYTES * 4
        with zipfile.ZipFile(tmp_cbz, "w") as zout:
            for issue_idx, item in enumerate(items, start=1):
                if cancel_event is not None and cancel_event.is_set():
                    raise ConversionCancelledError("Comic omnibus cancelled")

                src_path = str(item.get("path") or "").strip()
                if not src_path or not os.path.isfile(src_path):
                    raise FileNotFoundError(f"Файл комикса не найден: {src_path}")

                issue_title = _resolve_issue_title(item, issue_idx, default_book_prefix)
                issue_titles.append(issue_title)

                if resolve_comic_rtl(str(item.get("comic_manga") or ""), "auto"):
                    any_rtl = True
                    if not manga_tag:
                        manga_tag = str(item.get("comic_manga") or "YesAndRightToLeft")

                cover_modified = bool(item.get("cover_modified", False))
                custom_cover = item.get("cover_bytes") if cover_modified else None
                front_cover_idx = 0

                if src_path.lower().endswith(".pdf"):
                    from core.comic_pdf import PdfComicReader

                    with PdfComicReader(src_path) as pdf_reader:
                        if pdf_reader.page_count <= 0:
                            continue
                        chapter_bookmarks.append((total_pages, issue_title))
                        for page_idx in range(pdf_reader.page_count):
                            if cancel_event is not None and cancel_event.is_set():
                                raise ConversionCancelledError("Comic omnibus cancelled")
                            if page_idx == front_cover_idx and custom_cover:
                                raw_img = custom_cover
                            else:
                                raw_img = pdf_reader.render_page_bytes(page_idx, fmt="JPEG", quality=92)
                            arcname = f"{issue_idx:03d}/{page_idx + 1:04d}.jpg"
                            zout.writestr(arcname, raw_img, compress_type=zipfile.ZIP_STORED)
                            total_pages += 1
                    continue

                zip_src = src_path
                if src_path.lower().endswith(".cbr"):
                    from core.comic_rar import convert_cbr_to_cbz, is_zip_renamed_as_cbr

                    if not is_zip_renamed_as_cbr(src_path):
                        fd_c, tmp_c = tempfile.mkstemp(prefix="fbc_omni_cbr_", suffix=".cbz")
                        os.close(fd_c)
                        temp_cbr_files.append(tmp_c)
                        convert_cbr_to_cbz(src_path, tmp_c, overwrite=True)
                        zip_src = tmp_c

                with zipfile.ZipFile(zip_src, "r") as zin:
                    infos = validate_zip_entries_count(zin)
                    budget = ZipReadBudget(
                        max_total_bytes=MAX_COMIC_ARCHIVE_TOTAL_BYTES,
                        max_entry_bytes=max_entry,
                    )
                    entries = _list_comic_image_entries(infos)
                    if not entries:
                        continue

                    ci_info = _select_comic_info_entry(infos)
                    if ci_info is not None:
                        try:
                            raw_ci = read_zip_entry_streaming(zin, ci_info, max_bytes=MAX_COMIC_XML_BYTES, budget=budget)
                            parsed = parse_comic_info_xml(raw_ci)
                            if resolve_comic_rtl(parsed.get("manga"), "auto"):
                                any_rtl = True
                                if not manga_tag:
                                    manga_tag = str(parsed.get("manga") or "YesAndRightToLeft")
                            fc_idx = parsed.get("front_cover_index")
                            if isinstance(fc_idx, int) and 0 <= fc_idx < len(entries):
                                front_cover_idx = fc_idx
                        except Exception as exc:
                            logger.debug("Пропущен ComicInfo.xml при сборке омнибуса (%s): %s", src_path, exc)

                    chapter_bookmarks.append((total_pages, issue_title))
                    for page_idx, info in enumerate(entries):
                        if cancel_event is not None and cancel_event.is_set():
                            raise ConversionCancelledError("Comic omnibus cancelled")
                        ext = os.path.splitext(info.filename)[1].lower() or ".jpg"
                        if page_idx == front_cover_idx and custom_cover:
                            raw_img = custom_cover
                        else:
                            raw_img = read_zip_entry_streaming(zin, info, max_bytes=max_entry, budget=budget)
                        arcname = f"{issue_idx:03d}/{page_idx + 1:04d}{ext}"
                        zout.writestr(arcname, raw_img, compress_type=zipfile.ZIP_STORED)
                        total_pages += 1

            if total_pages == 0:
                raise ValueError("В выбранных комиксах не найдено ни одной страницы-изображения.")

            meta = _build_omnibus_meta(
                items,
                issue_titles,
                default_omnibus_suffix=default_omnibus_suffix,
                default_collection_title=default_collection_title,
            )
            ci_bytes = build_comic_info_xml(
                meta,
                page_count=total_pages,
                manga=manga_tag if any_rtl else None,
                page_bookmarks=chapter_bookmarks,
            )
            zout.writestr("ComicInfo.xml", ci_bytes, compress_type=zipfile.ZIP_DEFLATED)

        with zipfile.ZipFile(tmp_cbz, "r") as zchk:
            bad = zchk.testzip()
            if bad is not None:
                raise RuntimeError(f"Ошибка проверки целостности CBZ-омнибуса ({bad})")

        atomic_replace(tmp_cbz, target_cbz)
        return meta, chapter_bookmarks, total_pages, (manga_tag if any_rtl else "")
    except Exception:
        if os.path.exists(tmp_cbz):
            try:
                os.remove(tmp_cbz)
            except OSError:
                pass
        raise
    finally:
        for fp in temp_cbr_files:
            if os.path.exists(fp):
                try:
                    os.remove(fp)
                except OSError:
                    pass


def merge_comics_to_omnibus(
    items: Sequence[Mapping[str, Any]],
    out_path: str,
    *,
    app_settings: Mapping[str, Any] | None = None,
    default_omnibus_suffix: str = "Омнибус",
    default_collection_title: str = "Сборник",
    default_book_prefix: str = "Выпуск",
    image_color_profile: str = "none",
    jpeg_quality: int = 95,
    image_color_profile_custom: Mapping[str, Any] | None = None,
    cancel_event=None,
) -> dict[str, Any]:
    """Объединяет 2+ комикса (.cbz / .cbr) в единый том (.cbz, .epub, .kepub.epub или .pdf) с оглавлением."""
    if not items or len(items) < 2:
        raise ValueError("Для объединения в омнибус требуется минимум 2 комикса.")

    abs_out = os.path.abspath(out_path)
    out_fmt = _detect_omnibus_output_format(abs_out)

    if out_fmt == "cbz":
        meta, chapters, total_pages, _manga = _build_omnibus_cbz_archive(
            items,
            abs_out,
            default_omnibus_suffix=default_omnibus_suffix,
            default_collection_title=default_collection_title,
            default_book_prefix=default_book_prefix,
            cancel_event=cancel_event,
        )
        logger.info(
            "Собран CBZ-омнибус: %s (%d вып., %d стр.)",
            abs_out,
            len(items),
            total_pages,
        )
        return {
            "path": abs_out,
            "books_count": len(items),
            "page_count": total_pages,
            "chapters": chapters,
            "format": "cbz",
            "title": meta.get("title", ""),
        }

    # Для EPUB / KEPUB / PDF собираем временный CBZ-омнибус и конвертируем его через convert_comic_file
    tmp_work_dir = tempfile.mkdtemp(prefix="fbc_comic_omni_work_")
    try:
        tmp_cbz = os.path.join(tmp_work_dir, "omnibus.cbz")
        meta, chapters, total_pages, manga_tag = _build_omnibus_cbz_archive(
            items,
            tmp_cbz,
            default_omnibus_suffix=default_omnibus_suffix,
            default_collection_title=default_collection_title,
            default_book_prefix=default_book_prefix,
            cancel_event=cancel_event,
        )
        conv_out_dir = os.path.join(tmp_work_dir, "out")
        os.makedirs(conv_out_dir, exist_ok=True)
        comic_data = {
            "path": tmp_cbz,
            "source_format": "CBZ",
            "is_comic": True,
            "meta": meta,
            "comic_manga": manga_tag,
            "comic_bookmarks": chapters,
            "cover_modified": False,
        }
        created = convert_comic_file(
            comic_data,
            conv_out_dir,
            out_fmt if out_fmt in _COMIC_EPUB_FORMATS else "pdf",
            app_settings=app_settings,
            cancel_event=cancel_event,
            image_color_profile=image_color_profile,
            jpeg_quality=jpeg_quality,
            image_color_profile_custom=image_color_profile_custom,
        )
        if not created or not os.path.isfile(created[0]):
            raise RuntimeError("Не удалось создать итоговый файл комикс-омнибуса.")
        os.makedirs(os.path.dirname(abs_out) or ".", exist_ok=True)
        atomic_replace(created[0], abs_out, allow_cross_device=True)
        logger.info(
            "Собран комикс-омнибус (%s): %s (%d вып., %d стр.)",
            out_fmt.upper(),
            abs_out,
            len(items),
            total_pages,
        )
        return {
            "path": abs_out,
            "books_count": len(items),
            "page_count": total_pages,
            "chapters": chapters,
            "format": out_fmt,
            "title": meta.get("title", ""),
        }
    finally:
        shutil.rmtree(tmp_work_dir, ignore_errors=True)
