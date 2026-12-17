"""Headless-движок живого предпросмотра страниц комиксов CBZ/CBR/PDF (WYSIWYG-конвейер раскладки и E Ink)."""

from __future__ import annotations

import io
import os
import tempfile
import threading
import zipfile
from collections import OrderedDict
from dataclasses import dataclass

from core.comic_importer import (
    MAX_COMIC_ARCHIVE_TOTAL_BYTES,
    MAX_COMIC_COVER_BYTES,
    MAX_COMIC_XML_BYTES,
    _list_comic_image_entries,
    _select_comic_info_entry,
    parse_comic_info_xml,
)
from core.comic_layout import (
    ComicTransformConfig,
    _finalize_single_pil_page,
    _prepare_pil_page,
    can_merge_portrait_pages,
    is_double_spread,
    is_webtoon_strip,
    merge_portrait_pages,
    normalize_spread_mode,
    open_comic_image_safely,
    transform_comic_page,
)
from core.fb2.common import HAS_PIL, Image
from core.image_optimizer import get_eink_paper_preview_style, simulate_eink_preview_bytes
from core.logger import get_logger
from core.zip_security import ZipReadBudget, read_zip_entry_streaming, validate_zip_entries_count

logger = get_logger("comic_preview")

_RAW_PAGE_CACHE_MAX = 8


@dataclass(frozen=True)
class ComicPreviewOutputPage:
    """Одна итоговая страница предпросмотра (после раскладки и E Ink-оптимизации)."""

    processed_bytes: bytes
    display_bytes: bytes
    mime: str
    width: int
    height: int
    size_bytes: int
    label: str = ""


@dataclass(frozen=True)
class ComicPreviewResult:
    """Полный результат предпросмотра одной исходной страницы комикса."""

    source_index: int
    total_source_pages: int
    orig_bytes: bytes
    orig_width: int
    orig_height: int
    orig_size_bytes: int
    outputs: tuple[ComicPreviewOutputPage, ...]
    is_cover: bool = False
    was_split: bool = False
    was_merged: bool = False
    was_sliced: bool = False
    paper_bg: str = ""


class ComicPreviewSession:
    """Управляет чтением страниц CBZ/CBR/PDF и потоковым рендером предпросмотра с LRU-кэшем."""

    def __init__(
        self,
        comic_path: str,
        *,
        cover_override_bytes: bytes | None = None,
        manga_tag_override: str = "",
    ) -> None:
        self.comic_path = str(comic_path or "").strip()
        if not self.comic_path or not os.path.isfile(self.comic_path):
            raise FileNotFoundError(f"Файл комикса не найден: {self.comic_path}")
        if not HAS_PIL or Image is None:
            raise RuntimeError("Pillow не установлен — предпросмотр комиксов недоступен")

        self._lock = threading.RLock()
        self._cover_override_bytes = bytes(cover_override_bytes) if cover_override_bytes else None
        self._tmp_dir: tempfile.TemporaryDirectory | None = None
        self._zf: zipfile.ZipFile | None = None
        self._pdf_reader = None
        self._entries: list[zipfile.ZipInfo] = []
        self._raw_cache: OrderedDict[int, bytes] = OrderedDict()
        self._max_entry_bytes = MAX_COMIC_COVER_BYTES * 4

        self.manga_tag: str = str(manga_tag_override or "")
        self.front_cover_idx: int = 0
        self.bookmarks: list[tuple[int, str]] = []

        self._open_archive()

    def _open_archive(self) -> None:
        if self.comic_path.lower().endswith(".pdf"):
            from core.comic_pdf import PdfComicReader

            reader = PdfComicReader(self.comic_path)
            self._pdf_reader = reader
            self.bookmarks = reader.bookmarks
            return

        zip_path = self.comic_path
        if self.comic_path.lower().endswith(".cbr"):
            from core.comic_rar import convert_cbr_to_cbz, is_zip_renamed_as_cbr

            if not is_zip_renamed_as_cbr(self.comic_path):
                self._tmp_dir = tempfile.TemporaryDirectory(prefix="fbc_comic_preview_")
                zip_path = os.path.join(self._tmp_dir.name, "preview_source.cbz")
                convert_cbr_to_cbz(self.comic_path, zip_path, overwrite=True)

        zf = zipfile.ZipFile(zip_path, "r")
        try:
            infos = validate_zip_entries_count(zf)
            entries = _list_comic_image_entries(infos)
            if not entries:
                raise RuntimeError(
                    f"В архиве комикса не найдены изображения страниц: {os.path.basename(self.comic_path)}"
                )
            ci_info = _select_comic_info_entry(infos)
            if ci_info is not None:
                try:
                    budget = ZipReadBudget(
                        max_total_bytes=MAX_COMIC_XML_BYTES * 2,
                        max_entry_bytes=MAX_COMIC_XML_BYTES,
                    )
                    raw_xml = read_zip_entry_streaming(zf, ci_info, max_bytes=MAX_COMIC_XML_BYTES, budget=budget)
                    parsed = parse_comic_info_xml(raw_xml)
                    if not self.manga_tag:
                        self.manga_tag = str(parsed.get("manga") or "")
                    fc_idx = parsed.get("front_cover_index")
                    if isinstance(fc_idx, int) and 0 <= fc_idx < len(entries):
                        self.front_cover_idx = fc_idx
                    if parsed.get("bookmarks"):
                        self.bookmarks = list(parsed["bookmarks"])
                except Exception as exc:
                    logger.debug("Пропущено чтение ComicInfo.xml в превью %s: %s", self.comic_path, exc)
            self._zf = zf
            self._entries = entries
        except Exception:
            try:
                zf.close()
            except Exception:
                pass
            self.close()
            raise

    @property
    def page_count(self) -> int:
        if self._pdf_reader is not None:
            return self._pdf_reader.page_count
        return len(self._entries)

    def close(self) -> None:
        with self._lock:
            self._raw_cache.clear()
            if self._pdf_reader is not None:
                try:
                    self._pdf_reader.close()
                except Exception:
                    pass
                self._pdf_reader = None
            if self._zf is not None:
                try:
                    self._zf.close()
                except Exception:
                    pass
                self._zf = None
            if self._tmp_dir is not None:
                try:
                    self._tmp_dir.cleanup()
                except Exception:
                    pass
                self._tmp_dir = None

    def __enter__(self) -> ComicPreviewSession:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def read_raw_page(self, page_idx: int) -> bytes:
        """Читает исходные байты страницы комикса (с LRU-кэшем до 8 страниц)."""
        with self._lock:
            total = self.page_count
            if self._zf is None and self._pdf_reader is None:
                raise RuntimeError("Сессия предпросмотра комикса закрыта")
            idx = int(page_idx)
            if idx < 0 or idx >= total:
                raise IndexError(f"Номер страницы вне диапазона: {idx} (всего {total})")

            if idx == self.front_cover_idx and self._cover_override_bytes is not None:
                return self._cover_override_bytes

            cached = self._raw_cache.get(idx)
            if cached is not None:
                self._raw_cache.move_to_end(idx)
                return cached

            if self._pdf_reader is not None:
                raw = self._pdf_reader.render_page_bytes(idx, fmt="JPEG", quality=92, target_dpi=180, max_dim=2400)
            else:
                budget = ZipReadBudget(
                    max_total_bytes=MAX_COMIC_ARCHIVE_TOTAL_BYTES,
                    max_entry_bytes=self._max_entry_bytes,
                )
                raw = read_zip_entry_streaming(
                    self._zf, self._entries[idx], max_bytes=self._max_entry_bytes, budget=budget
                )
            self._raw_cache[idx] = raw
            while len(self._raw_cache) > _RAW_PAGE_CACHE_MAX:
                self._raw_cache.popitem(last=False)
            return raw

    def _probe_page_size(self, page_idx: int) -> tuple[int, int] | None:
        try:
            with self._lock:
                if self._pdf_reader is not None:
                    w_pt, h_pt = self._pdf_reader.get_page_size(page_idx)
                    return max(1, int(round(w_pt))), max(1, int(round(h_pt)))
            raw = self.read_raw_page(page_idx)
            with Image.open(io.BytesIO(raw)) as im:
                return int(im.size[0]), int(im.size[1])
        except Exception:
            return None

    def find_next_interesting_page(self, current_idx: int = 0) -> int | None:
        """Ищет следующую страницу с двойным разворотом или webtoon-лентой (кроме обложки)."""
        total = self.page_count
        if total <= 1:
            return None
        start = max(0, min(total - 1, int(current_idx)))
        for offset in range(1, total + 1):
            idx = (start + offset) % total
            if idx == self.front_cover_idx:
                continue
            size = self._probe_page_size(idx)
            if size is None:
                continue
            w, h = size
            if is_double_spread(w, h) or is_webtoon_strip(w, h, mode="auto"):
                return idx
        return None

    def render_preview_page(
        self,
        page_idx: int,
        config: ComicTransformConfig,
        *,
        simulate_eink: bool = True,
    ) -> ComicPreviewResult:
        """Рендерит предпросмотр одной страницы через реальный конвейер comic_layout + image_optimizer."""
        raw_bytes = self.read_raw_page(page_idx)
        is_cover = page_idx == self.front_cover_idx

        orig_im = open_comic_image_safely(raw_bytes, allow_tall_webtoon=True)
        if orig_im is None:
            raise RuntimeError("Не удалось открыть изображение страницы комикса")
        try:
            orig_w, orig_h = orig_im.size
        finally:
            try:
                orig_im.close()
            except Exception:
                pass

        spread_mode = normalize_spread_mode(config.spread_mode)
        was_merged = False
        was_split = False
        was_sliced = False
        raw_outputs: list[tuple[bytes, str, int, int]] = []

        if (
            spread_mode == "merge"
            and not is_cover
            and not is_double_spread(orig_w, orig_h)
            and not is_webtoon_strip(orig_w, orig_h, mode=config.webtoon_mode)
            and (page_idx + 1) < self.page_count
            and (page_idx + 1) != self.front_cover_idx
        ):
            next_raw = self.read_raw_page(page_idx + 1)
            img_a = _prepare_pil_page(raw_bytes)
            img_b = _prepare_pil_page(next_raw)
            try:
                if img_a is not None and img_b is not None and can_merge_portrait_pages(img_a.size, img_b.size):
                    merged = merge_portrait_pages(img_a, img_b, rtl=config.rtl)
                    try:
                        raw_outputs = [_finalize_single_pil_page(merged, config)]
                        was_merged = True
                    finally:
                        try:
                            merged.close()
                        except Exception:
                            pass
            finally:
                for im in (img_a, img_b):
                    if im is not None:
                        try:
                            im.close()
                        except Exception:
                            pass

        if not raw_outputs:
            raw_outputs = transform_comic_page(raw_bytes, config, is_cover=is_cover)
            if not is_cover:
                if is_webtoon_strip(orig_w, orig_h, mode=config.webtoon_mode) and len(raw_outputs) > 1:
                    was_sliced = True
                elif is_double_spread(orig_w, orig_h) and spread_mode in ("split", "split_and_keep") and len(raw_outputs) > 1:
                    was_split = True

        style = get_eink_paper_preview_style(
            config.image_color_profile,
            simulate_eink=simulate_eink,
            custom_profile=config.custom_profile,
        )
        paper_bg = str(style.get("paper_bg") or "") if simulate_eink else ""

        output_pages: list[ComicPreviewOutputPage] = []
        total_out = len(raw_outputs)
        for out_i, (proc_bytes, out_mime, w, h) in enumerate(raw_outputs, start=1):
            disp_bytes = proc_bytes
            if simulate_eink and (
                (config.image_color_profile and config.image_color_profile != "none") or config.custom_profile
            ):
                disp_bytes, _ = simulate_eink_preview_bytes(
                    proc_bytes,
                    mime=out_mime,
                    profile_id=config.image_color_profile,
                    custom_profile=config.custom_profile,
                )
            lbl = f"{out_i}/{total_out}" if total_out > 1 else ""
            output_pages.append(
                ComicPreviewOutputPage(
                    processed_bytes=proc_bytes,
                    display_bytes=disp_bytes,
                    mime=out_mime,
                    width=w,
                    height=h,
                    size_bytes=len(proc_bytes),
                    label=lbl,
                )
            )

        return ComicPreviewResult(
            source_index=page_idx,
            total_source_pages=self.page_count,
            orig_bytes=raw_bytes,
            orig_width=orig_w,
            orig_height=orig_h,
            orig_size_bytes=len(raw_bytes),
            outputs=tuple(output_pages),
            is_cover=is_cover,
            was_split=was_split,
            was_merged=was_merged,
            was_sliced=was_sliced,
            paper_bg=paper_bg,
        )
