"""Headless-чтение и рендер PDF-комиксов на базе pypdfium2 (без зависимостей от PyQt6)."""

from __future__ import annotations

import io
import math
import os
import re
import tempfile
import threading
import zipfile
from typing import Any

from core.fb2.common import HAS_PIL, ConversionCancelledError, Image
from core.fb2.metadata import _empty_meta, parse_library_author_name
from core.fb2_genres import normalize_genre_list
from core.fs_utils import atomic_replace
from core.image_optimizer import MAX_OPTIMIZE_IMAGE_PIXELS
from core.logger import get_logger

logger = get_logger("comic_pdf")

try:
    import pypdfium2 as pdfium

    HAS_PYPDFIUM2 = True
except ImportError:
    pdfium = None  # type: ignore[assignment]
    HAS_PYPDFIUM2 = False

# PDFium (libpdfium) не является потокобезопасным — все нативные вызовы сериализуются.
_PDFIUM_LOCK = threading.RLock()

MAX_PDF_COMIC_PAGES = 2000
MAX_PDF_FILE_BYTES = 1024 * 1024 * 1024  # 1 ГБ
MAX_PDF_RENDER_DIM = 16000
DEFAULT_PDF_RENDER_DPI = 200
DEFAULT_PDF_COVER_MAX_DIM = 1400
_PDF_MAGIC_SEARCH_BYTES = 1024

__all__ = [
    "DEFAULT_PDF_COVER_MAX_DIM",
    "DEFAULT_PDF_RENDER_DPI",
    "HAS_PYPDFIUM2",
    "MAX_PDF_COMIC_PAGES",
    "MAX_PDF_FILE_BYTES",
    "PdfComicReader",
    "convert_pdf_to_cbz",
    "extract_pdf_metadata_for_kobo",
    "inspect_pdf_comic",
    "is_pdf_path",
    "is_valid_pdf_file",
    "resolve_pdf_cbz_output_path",
]


def is_pdf_path(filepath: str | None) -> bool:
    """Возвращает True, если путь имеет расширение .pdf."""
    return str(filepath or "").strip().lower().endswith(".pdf")


def is_valid_pdf_file(filepath: str) -> bool:
    """Проверяет наличие файла, безопасный размер и сигнатуру %PDF- в первых 1024 байтах."""
    if not filepath or not os.path.isfile(filepath):
        return False
    try:
        size = os.path.getsize(filepath)
        if size <= 0 or size > MAX_PDF_FILE_BYTES:
            return False
        with open(filepath, "rb") as fh:
            head = fh.read(_PDF_MAGIC_SEARCH_BYTES)
        return b"%PDF-" in head
    except OSError:
        return False


def _require_pypdfium2() -> None:
    if not HAS_PYPDFIUM2 or pdfium is None:
        raise RuntimeError(
            "Библиотека pypdfium2 не установлена — чтение PDF-комиксов недоступно. "
            "Установите зависимость: pip install pypdfium2"
        )


def _compute_render_scale(
    w_pt: float,
    h_pt: float,
    *,
    scale: float | None = None,
    target_dpi: int | None = None,
    max_dim: int | None = None,
    max_pixels: int = MAX_OPTIMIZE_IMAGE_PIXELS,
) -> float:
    """Вычисляет безопасный коэффициент масштабирования PDF-страницы (72 pt = 1 inch)."""
    safe_w = max(1.0, float(w_pt or 1.0))
    safe_h = max(1.0, float(h_pt or 1.0))

    if scale is not None:
        eff_scale = max(0.1, min(6.0, float(scale)))
    elif max_dim is not None and int(max_dim) > 0:
        cap = float(max(64, int(max_dim)))
        eff_scale = cap / max(safe_w, safe_h)
        if target_dpi is not None and int(target_dpi) > 0:
            dpi_scale = max(72.0, min(400.0, float(target_dpi))) / 72.0
            eff_scale = min(eff_scale, dpi_scale)
    else:
        dpi_val = max(72.0, min(400.0, float(target_dpi or DEFAULT_PDF_RENDER_DPI)))
        eff_scale = dpi_val / 72.0

    # Ограничиваем максимальную сторону и общее число пикселей во избежание OOM
    max_side_scale = float(MAX_PDF_RENDER_DIM) / max(safe_w, safe_h)
    eff_scale = min(eff_scale, max_side_scale)

    px_limit = max(100_000, int(max_pixels or MAX_OPTIMIZE_IMAGE_PIXELS))
    est_pixels = (safe_w * eff_scale) * (safe_h * eff_scale)
    if est_pixels > px_limit:
        eff_scale *= math.sqrt(float(px_limit) / est_pixels)

    return max(0.05, eff_scale)


def _extract_pdf_toc_bookmarks(doc: Any, page_count: int) -> list[tuple[int, str]]:
    """Извлекает закладки оглавления (TOC) из PDF в формат [(page_idx, title), ...]."""
    bookmarks: list[tuple[int, str]] = []
    seen_pages: set[int] = set()
    try:
        for item in doc.get_toc():
            p_idx = getattr(item, "page_index", None)
            title = str(getattr(item, "title", "") or "").strip()
            if p_idx is None or not title:
                continue
            try:
                idx = int(p_idx)
            except (TypeError, ValueError):
                continue
            if 0 <= idx < page_count and idx not in seen_pages:
                seen_pages.add(idx)
                bookmarks.append((idx, title))
    except Exception as exc:
        logger.debug("Не удалось прочитать оглавление PDF: %s", exc)
    bookmarks.sort(key=lambda pair: pair[0])
    return bookmarks


def _build_meta_from_pdf_dict(raw_meta: dict[str, str], filepath: str) -> dict[str, Any]:
    """Преобразует словарь метаданных PDF (Title/Author/Subject/Keywords) в формат FBC GUI."""
    meta = _empty_meta()
    title = str(raw_meta.get("Title") or "").strip()
    author_raw = str(raw_meta.get("Author") or "").strip()
    subject = str(raw_meta.get("Subject") or "").strip()
    keywords = str(raw_meta.get("Keywords") or "").strip()

    if title:
        meta["title"] = title
    if author_raw:
        last, first, mid = parse_library_author_name(author_raw, author_order="first_last")
        meta["last"] = last
        meta["first"] = first
        meta["mid"] = mid
    if subject:
        meta["annotation"] = subject
    if keywords:
        parts = [g.strip() for g in re.split(r"[,;]", keywords) if g.strip()]
        meta["genres"] = normalize_genre_list(parts)

    if not meta["title"]:
        stem = os.path.splitext(os.path.basename(filepath))[0].strip()
        meta["title"] = stem

    return meta


class PdfComicReader:
    """Безопасный контекстный менеджер для ленивого чтения и рендера страниц PDF-комикса."""

    def __init__(self, filepath: str) -> None:
        _require_pypdfium2()
        self.filepath = str(filepath or "").strip()
        if not self.filepath or not os.path.isfile(self.filepath):
            raise FileNotFoundError(f"PDF-файл не найден: {self.filepath}")
        file_size = os.path.getsize(self.filepath)
        if file_size > MAX_PDF_FILE_BYTES:
            raise ValueError(f"PDF-файл превышает допустимый размер ({MAX_PDF_FILE_BYTES} байт)")
        if not is_valid_pdf_file(self.filepath):
            raise ValueError(f"Файл не является корректным PDF: {os.path.basename(self.filepath)}")

        with _PDFIUM_LOCK:
            try:
                doc = pdfium.PdfDocument(self.filepath)
            except Exception as exc:
                raise ValueError(f"Не удалось открыть PDF '{os.path.basename(self.filepath)}': {exc}") from exc

            try:
                n_pages = len(doc)
                if n_pages <= 0:
                    raise ValueError(f"PDF-файл не содержит страниц: {os.path.basename(self.filepath)}")
                if n_pages > MAX_PDF_COMIC_PAGES:
                    raise ValueError(
                        f"PDF-файл содержит слишком много страниц ({n_pages} > {MAX_PDF_COMIC_PAGES}): "
                        f"{os.path.basename(self.filepath)}"
                    )
                self._doc = doc
                self._page_count = n_pages
                try:
                    self._raw_meta: dict[str, str] = dict(doc.get_metadata_dict() or {})
                except Exception:
                    self._raw_meta = {}
                self._bookmarks: list[tuple[int, str]] = _extract_pdf_toc_bookmarks(doc, n_pages)
            except Exception:
                try:
                    doc.close()
                except Exception:
                    pass
                raise

    @property
    def page_count(self) -> int:
        return self._page_count

    @property
    def raw_metadata(self) -> dict[str, str]:
        return dict(self._raw_meta)

    @property
    def bookmarks(self) -> list[tuple[int, str]]:
        return list(self._bookmarks)

    def close(self) -> None:
        with _PDFIUM_LOCK:
            if self._doc is not None:
                try:
                    self._doc.close()
                except Exception:
                    pass
                self._doc = None

    def __enter__(self) -> PdfComicReader:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def _ensure_open(self) -> Any:
        if self._doc is None:
            raise RuntimeError("PDF-документ уже закрыт")
        return self._doc

    def get_page_size(self, page_idx: int) -> tuple[float, float]:
        """Возвращает размеры страницы (width_pt, height_pt) в пунктах без растеризации."""
        idx = int(page_idx)
        if idx < 0 or idx >= self._page_count:
            raise IndexError(f"Номер страницы PDF вне диапазона: {idx} (всего {self._page_count})")
        with _PDFIUM_LOCK:
            doc = self._ensure_open()
            w_pt, h_pt = doc.get_page_size(idx)
        return float(w_pt), float(h_pt)

    def render_page_pil(
        self,
        page_idx: int,
        *,
        scale: float | None = None,
        target_dpi: int | None = DEFAULT_PDF_RENDER_DPI,
        max_dim: int | None = None,
        max_pixels: int = MAX_OPTIMIZE_IMAGE_PIXELS,
    ):
        """Растеризует страницу PDF в PIL.Image (RGB) с гарантированным освобождением нативных ресурсов."""
        if not HAS_PIL or Image is None:
            raise RuntimeError("Pillow не установлен — рендер PDF-страниц недоступен")
        idx = int(page_idx)
        if idx < 0 or idx >= self._page_count:
            raise IndexError(f"Номер страницы PDF вне диапазона: {idx} (всего {self._page_count})")
        with _PDFIUM_LOCK:
            doc = self._ensure_open()
            w_pt, h_pt = doc.get_page_size(idx)
            eff_scale = _compute_render_scale(
                float(w_pt),
                float(h_pt),
                scale=scale,
                target_dpi=target_dpi,
                max_dim=max_dim,
                max_pixels=max_pixels,
            )
            page = doc[idx]
            bitmap = None
            try:
                bitmap = page.render(scale=eff_scale)
                pil_img = bitmap.to_pil()
            finally:
                if bitmap is not None:
                    try:
                        bitmap.close()
                    except Exception:
                        pass
                try:
                    page.close()
                except Exception:
                    pass
        if pil_img.mode != "RGB":
            converted = pil_img.convert("RGB")
            try:
                pil_img.close()
            except Exception:
                pass
            return converted
        return pil_img

    def render_page_bytes(
        self,
        page_idx: int,
        *,
        fmt: str = "JPEG",
        quality: int = 92,
        scale: float | None = None,
        target_dpi: int | None = DEFAULT_PDF_RENDER_DPI,
        max_dim: int | None = None,
        max_pixels: int = MAX_OPTIMIZE_IMAGE_PIXELS,
    ) -> bytes:
        """Растеризует страницу PDF и кодирует её в JPEG/PNG байты."""
        pil_img = self.render_page_pil(
            page_idx,
            scale=scale,
            target_dpi=target_dpi,
            max_dim=max_dim,
            max_pixels=max_pixels,
        )
        try:
            buf = io.BytesIO()
            out_fmt = str(fmt or "JPEG").strip().upper()
            if out_fmt == "PNG":
                pil_img.save(buf, format="PNG", optimize=True)
            else:
                q = max(40, min(100, int(quality)))
                pil_img.save(buf, format="JPEG", quality=q, optimize=True)
            return buf.getvalue()
        finally:
            try:
                pil_img.close()
            except Exception:
                pass


def inspect_pdf_comic(filepath: str) -> dict[str, Any]:
    """Читает PDF-комикс: извлекает метаданные, оглавление, число страниц и рендерит обложку (стр. 1)."""
    with PdfComicReader(filepath) as reader:
        meta = _build_meta_from_pdf_dict(reader.raw_metadata, filepath)
        page_count = reader.page_count
        bookmarks = reader.bookmarks

        cover_bytes: bytes | None = None
        cover_mime: str | None = None
        try:
            cover_bytes = reader.render_page_bytes(
                0,
                fmt="JPEG",
                quality=88,
                target_dpi=150,
                max_dim=DEFAULT_PDF_COVER_MAX_DIM,
            )
            cover_mime = "image/jpeg"
        except Exception as exc:
            logger.warning("Не удалось отрендерить обложку PDF %s: %s", filepath, exc)

    warnings: list[str] = []
    if not str(meta.get("title") or "").strip():
        warnings.append("no_title")
    if not (str(meta.get("last") or "").strip() or str(meta.get("first") or "").strip()):
        warnings.append("no_author")
    if not cover_bytes:
        warnings.append("no_cover")

    pages = [f"page_{i:04d}.jpg" for i in range(1, page_count + 1)]
    return {
        "meta": meta,
        "cover_bytes": cover_bytes,
        "cover_mime": cover_mime,
        "cover_entry": pages[0] if pages else None,
        "page_count": page_count,
        "pages": pages,
        "comic_info_entry": None,
        "manga": "",
        "bookmarks": bookmarks,
        "warnings": warnings,
        "source_format": "PDF",
    }


def extract_pdf_metadata_for_kobo(filepath: str) -> dict[str, Any]:
    """Быстрое извлечение метаданных PDF без растеризации страниц (для Kobo/библиотеки)."""
    out: dict[str, Any] = {"title": "", "author": "", "series": "", "series_index": "", "genres": []}
    if not filepath or not os.path.isfile(filepath) or not is_pdf_path(filepath):
        return out
    try:
        with PdfComicReader(filepath) as reader:
            meta = _build_meta_from_pdf_dict(reader.raw_metadata, filepath)
    except Exception as exc:
        logger.debug("Не удалось прочитать метаданные PDF '%s': %s", os.path.basename(filepath), exc)
        return out

    parts = [str(meta.get(k) or "").strip() for k in ("first", "mid", "last")]
    return {
        "title": str(meta.get("title") or "").strip(),
        "author": " ".join(p for p in parts if p),
        "series": str(meta.get("series") or "").strip(),
        "series_index": str(meta.get("num") or "").strip(),
        "genres": list(meta.get("genres") or []),
    }


def resolve_pdf_cbz_output_path(
    pdf_path: str,
    *,
    output_dir: str | None = None,
    overwrite: bool = False,
) -> str:
    """Подбирает путь выходного .cbz рядом с исходным .pdf (или в output_dir)."""
    abs_pdf = os.path.abspath(pdf_path)
    parent = os.path.abspath(output_dir) if output_dir else os.path.dirname(abs_pdf)
    base_stem = os.path.splitext(os.path.basename(abs_pdf))[0] or "comic"
    cand = os.path.join(parent, f"{base_stem}.cbz")
    if overwrite or not os.path.exists(cand):
        return cand
    for idx in range(2, 10_000):
        numbered = os.path.join(parent, f"{base_stem} ({idx}).cbz")
        if not os.path.exists(numbered):
            return numbered
    raise RuntimeError(f"Не удалось подобрать свободное имя для {base_stem}.cbz")


def convert_pdf_to_cbz(
    pdf_path: str,
    cbz_path: str | None = None,
    *,
    output_dir: str | None = None,
    dpi: int = DEFAULT_PDF_RENDER_DPI,
    quality: int = 92,
    overwrite: bool = False,
    cancel_event=None,
) -> str:
    """Атомарно конвертирует PDF-комикс в чистый архив .cbz (JPEG-страницы + ComicInfo.xml)."""
    from core.comic_importer import build_comic_info_xml

    target_cbz = os.path.abspath(cbz_path) if cbz_path else resolve_pdf_cbz_output_path(
        pdf_path, output_dir=output_dir, overwrite=overwrite
    )
    target_dir = os.path.dirname(target_cbz) or "."
    os.makedirs(target_dir, exist_ok=True)
    fd, tmp_cbz = tempfile.mkstemp(prefix=".fbc_pdf2cbz_", suffix=".cbz", dir=target_dir)
    os.close(fd)

    try:
        with PdfComicReader(pdf_path) as reader:
            meta = _build_meta_from_pdf_dict(reader.raw_metadata, pdf_path)
            bookmarks = reader.bookmarks
            with zipfile.ZipFile(tmp_cbz, "w") as zout:
                for idx in range(reader.page_count):
                    if cancel_event is not None and cancel_event.is_set():
                        raise ConversionCancelledError("PDF to CBZ conversion cancelled")
                    raw_jpg = reader.render_page_bytes(idx, fmt="JPEG", quality=quality, target_dpi=dpi)
                    zout.writestr(f"{idx + 1:04d}.jpg", raw_jpg, compress_type=zipfile.ZIP_STORED)

                ci_bytes = build_comic_info_xml(
                    meta,
                    page_count=reader.page_count,
                    page_bookmarks=bookmarks or None,
                )
                zout.writestr("ComicInfo.xml", ci_bytes, compress_type=zipfile.ZIP_DEFLATED)

        with zipfile.ZipFile(tmp_cbz, "r") as zchk:
            bad = zchk.testzip()
            if bad is not None:
                raise RuntimeError(f"Ошибка проверки целостности CBZ ({bad})")

        atomic_replace(tmp_cbz, target_cbz)
        return target_cbz
    except Exception:
        if os.path.exists(tmp_cbz):
            try:
                os.remove(tmp_cbz)
            except OSError:
                pass
        raise
