"""Базовый текстовый импорт PDF-книг в FB2 2.1 XML на базе pypdfium2 (без зависимостей от PyQt6).

Содержит автоопределение типа PDF (текстовая книга vs комикс/скан), очистку колонтитулов,
склейку переносов и разорванных строк в абзацы, а также разбивку на главы по оглавлению PDF (TOC)
и текстовым заголовкам.
"""

from __future__ import annotations

import math
import os
import re
import xml.etree.ElementTree as ET
from collections import Counter
from typing import Any

from core.comic_pdf import (
    _PDFIUM_LOCK,
    HAS_PYPDFIUM2,
    MAX_PDF_COMIC_PAGES,
    PdfComicReader,
    _build_meta_from_pdf_dict,
    is_pdf_path,
    is_valid_pdf_file,
    pdfium,
)
from core.doc_common import (
    _append_notes_and_binaries,
    _build_fb2_shell,
    _infer_author_title_from_filename,
)
from core.epub_importer import _XML_INVALID_CHARS_RE, _fb2_tag
from core.fb2.common import XLINK_NS
from core.fb2.xml_io import serialize_fb2_root
from core.logger import get_logger

logger = get_logger("pdf_text_importer")

MAX_PDF_TEXT_PAGES = MAX_PDF_COMIC_PAGES
MAX_PDF_TEXT_CHARS = 30_000_000
DEFAULT_PDF_TEXT_SAMPLE_PAGES = 8
MIN_TEXT_PAGE_CHARS = 120
MIN_AVG_TEXT_CHARS = 150
MIN_SHORT_DOC_TEXT_CHARS = 200
DEFAULT_TEXT_PDF_COVER_DPI = 120
DEFAULT_TEXT_PDF_COVER_MAX_DIM = 1000

_PDF_MODE_VALUES = frozenset({"auto", "comic", "text"})

_WORD_CHAR_RE = re.compile(r"[A-Za-zА-Яа-яЁё0-9]")
_CYRILLIC_RE = re.compile(r"[А-Яа-яЁё]")
_LATIN_RE = re.compile(r"[A-Za-z]")
_PAGE_NUMBER_LINE_RE = re.compile(r"^\s*(?:[-–—•·]\s*)?(?:(?:стр\.?|page|p\.)\s*)?\d{1,5}(?:\s*[-–—•·])?\s*$", re.IGNORECASE)
_DIGITS_RE = re.compile(r"\d+")
_MULTI_SPACE_RE = re.compile(r"[ \t\u00a0]+")
_HYPHEN_END_RE = re.compile(r"[A-Za-zА-Яа-яЁё][-\u2010]$")
_LOWER_START_RE = re.compile(r"^[a-zа-яё]")
_SENTENCE_END_RE = re.compile(r'[.!?…»"\)\]]\s*$')
_DIALOGUE_START_RE = re.compile(r"^\s*[—–\-]\s+")
_UPPER_START_RE = re.compile(r"^[A-ZА-ЯЁ«\"'\[(0-9]")
_CHAPTER_HEADING_RE = re.compile(
    r"^(?:(?:глава|часть|книга|том|раздел|пролог|эпилог|введение|заключение|предисловие|послесловие|"
    r"chapter|part|book|section|prologue|epilogue|introduction|preface|afterword)\b[^\n]{0,120}|"
    r"[IVXLCDM]{1,7}\.?(?:\s+[^\n]{1,100})?)$",
    re.IGNORECASE,
)

__all__ = [
    "DEFAULT_PDF_TEXT_SAMPLE_PAGES",
    "MAX_PDF_TEXT_CHARS",
    "MAX_PDF_TEXT_PAGES",
    "PdfTextImportError",
    "classify_pdf_content",
    "is_comic_source_file",
    "is_text_pdf_file",
    "pdf_to_fb2_bytes",
    "resolve_pdf_import_mode",
]


class PdfTextImportError(RuntimeError):
    """Ошибка извлечения текста или сборки FB2 из PDF-книги."""


def _select_sample_page_indices(page_count: int, max_samples: int = DEFAULT_PDF_TEXT_SAMPLE_PAGES) -> list[int]:
    """Выбирает равномерно распределённые индексы страниц для быстрой классификации PDF."""
    if page_count <= 0:
        return []
    cap = max(1, int(max_samples))
    if page_count <= cap:
        return list(range(page_count))
    # Пропускаем обложку (стр. 0), чтобы не исказить статистику текстовой книги с графической обложкой
    start = 1 if page_count >= 3 else 0
    end = page_count - 1
    if cap == 1:
        return [start]
    step = (end - start) / float(cap - 1)
    indices: list[int] = []
    seen: set[int] = set()
    for i in range(cap):
        idx = min(end, max(start, int(round(start + i * step))))
        if idx not in seen:
            seen.add(idx)
            indices.append(idx)
    return indices


def _extract_single_page_text_locked(doc: Any, page_idx: int) -> str:
    """Извлекает сырой текст одной страницы PDF (вызывать строго внутри _PDFIUM_LOCK)."""
    page = doc[page_idx]
    textpage = None
    try:
        textpage = page.get_textpage()
        raw = textpage.get_text_range() or ""
    finally:
        if textpage is not None:
            try:
                textpage.close()
            except Exception:
                pass
        try:
            page.close()
        except Exception:
            pass
    return _XML_INVALID_CHARS_RE.sub("", raw).replace("\r\n", "\n").replace("\r", "\n")


def _count_meaningful_chars(text: str) -> int:
    if not text:
        return 0
    return len(_WORD_CHAR_RE.findall(text))


def classify_pdf_content(
    filepath: str,
    *,
    sample_pages: int = DEFAULT_PDF_TEXT_SAMPLE_PAGES,
) -> dict[str, Any]:
    """Определяет, является ли PDF текстовой книгой ('text') или сканом/комиксом ('comic')."""
    default_comic = {
        "kind": "comic",
        "is_text_pdf": False,
        "page_count": 0,
        "sampled_pages": 0,
        "pages_with_text": 0,
        "avg_chars_per_page": 0.0,
        "total_sampled_chars": 0,
    }
    if not HAS_PYPDFIUM2 or pdfium is None or not filepath or not is_valid_pdf_file(filepath):
        return default_comic

    try:
        with _PDFIUM_LOCK:
            doc = pdfium.PdfDocument(filepath)
            try:
                page_count = len(doc)
                if page_count <= 0:
                    return default_comic
                indices = _select_sample_page_indices(page_count, max_samples=sample_pages)
                char_counts: list[int] = []
                for idx in indices:
                    try:
                        txt = _extract_single_page_text_locked(doc, idx)
                        char_counts.append(_count_meaningful_chars(txt))
                    except Exception:
                        char_counts.append(0)
            finally:
                try:
                    doc.close()
                except Exception:
                    pass
    except Exception as exc:
        logger.debug("Не удалось классифицировать PDF '%s': %s", os.path.basename(filepath), exc)
        return default_comic

    sampled = len(char_counts)
    total_chars = sum(char_counts)
    avg_chars = (total_chars / float(sampled)) if sampled > 0 else 0.0
    pages_with_text = sum(1 for c in char_counts if c >= MIN_TEXT_PAGE_CHARS)

    if sampled == 0:
        is_text = False
    elif page_count <= 2:
        is_text = total_chars >= MIN_SHORT_DOC_TEXT_CHARS and pages_with_text >= 1
    else:
        min_text_pages = max(1, int(math.ceil(sampled * 0.5)))
        is_text = pages_with_text >= min_text_pages and avg_chars >= MIN_AVG_TEXT_CHARS

    return {
        "kind": "text" if is_text else "comic",
        "is_text_pdf": is_text,
        "page_count": page_count,
        "sampled_pages": sampled,
        "pages_with_text": pages_with_text,
        "avg_chars_per_page": round(avg_chars, 1),
        "total_sampled_chars": total_chars,
    }


def is_text_pdf_file(filepath: str | None) -> bool:
    """Возвращает True, если файл является текстовым PDF (книгой/документом), а не сканом/комиксом."""
    if not is_pdf_path(filepath):
        return False
    return bool(classify_pdf_content(str(filepath)).get("is_text_pdf", False))


def resolve_pdf_import_mode(filepath: str | None, mode: str = "auto") -> str:
    """Возвращает 'text' или 'comic' для PDF с учётом режима ('auto' | 'comic' | 'text')."""
    norm = str(mode or "auto").strip().lower()
    if norm not in _PDF_MODE_VALUES:
        norm = "auto"
    if norm in ("comic", "text"):
        return norm
    return "text" if is_text_pdf_file(filepath) else "comic"


def is_comic_source_file(filepath: str | None, *, pdf_mode: str = "auto") -> bool:
    """Возвращает True, если файл нужно обрабатывать комикс-конвейером (.cbz, .cbr или комикс/скан .pdf)."""
    low = str(filepath or "").strip().lower()
    if low.endswith((".cbz", ".cbr")):
        return True
    if low.endswith(".pdf"):
        return resolve_pdf_import_mode(filepath, mode=pdf_mode) == "comic"
    return False


def _normalize_header_pattern(line: str) -> str:
    clean = _MULTI_SPACE_RE.sub(" ", line.strip()).lower()
    return _DIGITS_RE.sub("#", clean)


def _strip_running_headers_and_footers(pages_lines: list[list[str]]) -> list[list[str]]:
    """Удаляет повторяющиеся верхние/нижние колонтитулы и одиночные номера страниц."""
    n_pages = len(pages_lines)
    if n_pages == 0:
        return pages_lines

    top_counter: Counter[str] = Counter()
    bot_counter: Counter[str] = Counter()
    for lines in pages_lines:
        non_empty = [ln.strip() for ln in lines if ln.strip()]
        if not non_empty:
            continue
        first = non_empty[0]
        last = non_empty[-1]
        if len(first) <= 80:
            top_counter[_normalize_header_pattern(first)] += 1
        if len(last) <= 80:
            bot_counter[_normalize_header_pattern(last)] += 1

    min_repeat = max(3, int(math.ceil(n_pages * 0.4)))
    repeated_tops = {pat for pat, cnt in top_counter.items() if n_pages >= 4 and cnt >= min_repeat}
    repeated_bots = {pat for pat, cnt in bot_counter.items() if n_pages >= 4 and cnt >= min_repeat}

    cleaned_pages: list[list[str]] = []
    for lines in pages_lines:
        # Убираем ведущие/хвостовые пустые строки
        start = 0
        end = len(lines)
        while start < end and not lines[start].strip():
            start += 1
        while end > start and not lines[end - 1].strip():
            end -= 1
        cur = list(lines[start:end])

        if cur:
            first_s = cur[0].strip()
            if _PAGE_NUMBER_LINE_RE.match(first_s) or (
                len(first_s) <= 80 and _normalize_header_pattern(first_s) in repeated_tops
            ):
                cur.pop(0)
        if cur:
            last_s = cur[-1].strip()
            if _PAGE_NUMBER_LINE_RE.match(last_s) or (
                len(last_s) <= 80 and _normalize_header_pattern(last_s) in repeated_bots
            ):
                cur.pop()

        cleaned_pages.append(cur)
    return cleaned_pages


def _reconstruct_paragraphs_from_lines(lines: list[str]) -> list[tuple[str, str]]:
    """Склеивает визуальные переносы строк PDF в абзацы и определяет заголовки.

    Возвращает список кортежей ``(kind, text)``, где ``kind`` — ``'heading'`` или ``'p'``.
    """
    non_empty_lens = sorted(len(ln.strip()) for ln in lines if ln.strip())
    typical_len = non_empty_lens[int(len(non_empty_lens) * 0.75)] if non_empty_lens else 65
    short_line_threshold = max(25, int(typical_len * 0.78))

    blocks: list[tuple[str, str]] = []
    buf = ""
    prev_line_len = 0

    def _flush() -> None:
        nonlocal buf, prev_line_len
        clean = _MULTI_SPACE_RE.sub(" ", buf).strip()
        if clean:
            blocks.append(("p", clean))
        buf = ""
        prev_line_len = 0

    for raw_ln in lines:
        ln = raw_ln.replace("\u00ad", "")
        stripped = _MULTI_SPACE_RE.sub(" ", ln).strip()
        if not stripped:
            _flush()
            continue

        if len(stripped) <= 100 and _CHAPTER_HEADING_RE.match(stripped):
            _flush()
            blocks.append(("heading", stripped))
            continue

        if not buf:
            buf = stripped
            prev_line_len = len(stripped)
            continue

        # 1. Склейка переноса слова по дефису на конце предыдущей строки
        if _HYPHEN_END_RE.search(buf) and _LOWER_START_RE.match(stripped):
            buf = buf[:-1] + stripped
            prev_line_len = len(stripped)
            continue

        # 2. Начало прямой речи — всегда новый абзац
        if _DIALOGUE_START_RE.match(stripped):
            _flush()
            buf = stripped
            prev_line_len = len(stripped)
            continue

        # 3. Конец предложения на короткой строке + заглавная буква на следующей -> новый абзац
        if (
            _SENTENCE_END_RE.search(buf)
            and prev_line_len <= short_line_threshold
            and _UPPER_START_RE.match(stripped)
        ):
            _flush()
            buf = stripped
            prev_line_len = len(stripped)
            continue

        # Иначе — продолжение текущего абзаца
        buf = f"{buf} {stripped}"
        prev_line_len = len(stripped)

    _flush()
    return blocks


def _detect_language(sample_text: str) -> str:
    cyr = len(_CYRILLIC_RE.findall(sample_text))
    lat = len(_LATIN_RE.findall(sample_text))
    if cyr == 0 and lat == 0:
        return "ru"
    return "ru" if cyr >= lat else "en"


def pdf_to_fb2_bytes(
    filepath: str,
    *,
    include_cover: bool = True,
    max_pages: int = MAX_PDF_TEXT_PAGES,
) -> bytes:
    """Конвертирует текстовый PDF в FB2 2.1 XML с метаданными, оглавлением, обложкой и очисткой абзацев."""
    if not filepath or not os.path.isfile(filepath):
        raise PdfTextImportError(f"PDF-файл не найден: {filepath}")
    if not HAS_PYPDFIUM2 or pdfium is None:
        raise PdfTextImportError("Библиотека pypdfium2 не установлена — импорт текстовых PDF недоступен.")

    cover_bytes: bytes | None = None
    pages_raw_lines: list[list[str]] = []
    bookmarks: list[tuple[int, str]] = []
    raw_meta: dict[str, str] = {}

    try:
        with PdfComicReader(filepath) as reader:
            raw_meta = reader.raw_metadata
            bookmarks = reader.bookmarks
            page_limit = min(reader.page_count, max(1, int(max_pages)))

            if include_cover and reader.page_count > 0:
                try:
                    cover_bytes = reader.render_page_bytes(
                        0,
                        fmt="JPEG",
                        quality=86,
                        target_dpi=DEFAULT_TEXT_PDF_COVER_DPI,
                        max_dim=DEFAULT_TEXT_PDF_COVER_MAX_DIM,
                    )
                except Exception as exc:
                    logger.debug("Не удалось отрендерить обложку текстового PDF %s: %s", filepath, exc)

            total_chars = 0
            with _PDFIUM_LOCK:
                doc = reader._ensure_open()
                for idx in range(page_limit):
                    page_text = _extract_single_page_text_locked(doc, idx)
                    total_chars += len(page_text)
                    if total_chars > MAX_PDF_TEXT_CHARS:
                        logger.warning(
                            "Достигнут лимит извлекаемого текста PDF (%d символов) на стр. %d/%d",
                            MAX_PDF_TEXT_CHARS,
                            idx + 1,
                            page_limit,
                        )
                        break
                    pages_raw_lines.append(page_text.splitlines())
    except PdfTextImportError:
        raise
    except Exception as exc:
        raise PdfTextImportError(f"Не удалось прочитать текстовый PDF '{os.path.basename(filepath)}': {exc}") from exc

    cleaned_pages = _strip_running_headers_and_footers(pages_raw_lines)

    # Метаданные: приоритет PDF Info Dict, фоллбэк на имя файла
    pdf_meta = _build_meta_from_pdf_dict(raw_meta, filepath)
    fb_authors, fb_title = _infer_author_title_from_filename(filepath)

    title = str(pdf_meta.get("title") or "").strip() or fb_title
    first = str(pdf_meta.get("first") or "").strip()
    mid = str(pdf_meta.get("mid") or "").strip()
    last = str(pdf_meta.get("last") or "").strip()
    authors = [(first, mid, last)] if (first or mid or last) else fb_authors
    genres = list(pdf_meta.get("genres") or []) or ["unrecognised"]
    annotation = str(pdf_meta.get("annotation") or "").strip()

    lang_sample = " ".join(" ".join(pg) for pg in cleaned_pages[:5])[:10_000]
    lang = _detect_language(lang_sample)

    fb2, body = _build_fb2_shell(
        title=title,
        authors=authors,
        genres=genres,
        lang=lang,
        annotation=annotation,
        program_used="FBC GUI PDF Text Importer",
    )

    binaries: dict[str, tuple[str, bytes]] = {}
    if cover_bytes:
        ti = fb2.find(f".//{_fb2_tag('title-info')}")
        if ti is not None:
            cp = ET.SubElement(ti, _fb2_tag("coverpage"))
            ET.SubElement(cp, _fb2_tag("image"), {f"{{{XLINK_NS}}}href": "#cover.jpg"})
        binaries["cover.jpg"] = ("image/jpeg", cover_bytes)

    toc_by_page: dict[int, str] = {}
    for p_idx, b_title in bookmarks:
        if 0 <= p_idx < len(cleaned_pages) and p_idx not in toc_by_page:
            toc_by_page[p_idx] = b_title.strip()

    cur_sec = ET.SubElement(body, _fb2_tag("section"))
    total_paragraphs = 0

    for p_idx, lines in enumerate(cleaned_pages):
        toc_title = toc_by_page.get(p_idx, "")
        if toc_title:
            if len(cur_sec) > 0:
                cur_sec = ET.SubElement(body, _fb2_tag("section"))
            t_el = ET.SubElement(cur_sec, _fb2_tag("title"))
            ET.SubElement(t_el, _fb2_tag("p")).text = toc_title

        blocks = _reconstruct_paragraphs_from_lines(lines)
        for kind, text_val in blocks:
            if kind == "heading":
                # Не дублируем заголовок, если TOC уже открыл секцию с тем же названием
                if toc_title and text_val.lower() == toc_title.lower():
                    toc_title = ""
                    continue
                if len(cur_sec) > 0:
                    cur_sec = ET.SubElement(body, _fb2_tag("section"))
                t_el = ET.SubElement(cur_sec, _fb2_tag("title"))
                ET.SubElement(t_el, _fb2_tag("p")).text = text_val
            else:
                ET.SubElement(cur_sec, _fb2_tag("p")).text = text_val
                total_paragraphs += 1

    if len(cur_sec) == 0 and len(body) > 1:
        body.remove(cur_sec)
    if total_paragraphs == 0 and (len(body) == 0 or (len(body) == 1 and len(body[0]) == 0)):
        if len(body) == 0:
            ET.SubElement(body, _fb2_tag("section"))
        ET.SubElement(body[0], _fb2_tag("p")).text = title

    _append_notes_and_binaries(fb2, {}, binaries)
    return serialize_fb2_root(fb2)
