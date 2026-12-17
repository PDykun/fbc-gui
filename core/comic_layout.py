"""Headless-конвейер раскладки страниц комиксов: развороты (spread split/rotate/merge), webtoon-нарезка и E Ink."""

from __future__ import annotations

import io
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any

from core.fb2.common import HAS_PIL, ConversionCancelledError, Image, ImageOps
from core.image_optimizer import MAX_OPTIMIZE_IMAGE_PIXELS, optimize_image_bytes

try:
    from PIL import ImageChops
except ImportError:
    ImageChops = None

SPREAD_MODES: tuple[str, ...] = ("off", "split", "rotate", "split_and_keep", "merge")
WEBTOON_MODES: tuple[str, ...] = ("off", "auto", "force")
SPREAD_ASPECT_THRESHOLD: float = 1.2
WEBTOON_ASPECT_THRESHOLD: float = 2.5
MAX_WEBTOON_IMAGE_PIXELS: int = 80_000_000
MAX_WEBTOON_STRIP_WIDTH: int = 2560


@dataclass(frozen=True)
class ComicTransformConfig:
    """Параметры геометрической и цветовой обработки страниц комикса."""

    crop_margins: bool = False
    fit_screen: bool = True
    screen_width: int = 1264
    screen_height: int = 1680
    rtl: bool = False
    spread_mode: str = "off"
    webtoon_mode: str = "off"
    image_color_profile: str = "none"
    jpeg_quality: int = 95
    custom_profile: Mapping[str, Any] | None = None
    reduce_rainbow: str = "off"


def normalize_spread_mode(value: str | None) -> str:
    raw = str(value or "off").strip().lower()
    return raw if raw in SPREAD_MODES else "off"


def normalize_webtoon_mode(value: str | None) -> str:
    raw = str(value or "off").strip().lower()
    return raw if raw in WEBTOON_MODES else "off"


def build_comic_transform_config(
    app_settings: Mapping[str, Any] | None = None,
    *,
    rtl: bool = False,
    image_color_profile: str = "none",
    jpeg_quality: int = 95,
    custom_profile: Mapping[str, Any] | None = None,
) -> ComicTransformConfig:
    """Собирает ComicTransformConfig из словаря настроек приложения."""
    settings = app_settings or {}
    crop_margins = str(settings.get("comic_crop_margins", "false")).strip().lower() == "true"
    fit_screen = str(settings.get("comic_fit_screen", "true")).strip().lower() == "true"
    try:
        screen_w = int(settings.get("screen_width", "1264"))
    except (TypeError, ValueError):
        screen_w = 1264
    try:
        screen_h = int(settings.get("screen_height", "1680"))
    except (TypeError, ValueError):
        screen_h = 1680
    spread_mode = normalize_spread_mode(settings.get("comic_spread_mode", "off"))
    webtoon_mode = normalize_webtoon_mode(settings.get("comic_webtoon_mode", "off"))
    reduce_rainbow = str(settings.get("comic_kaleido_anti_moire", "auto")).strip().lower()
    if reduce_rainbow not in ("off", "auto", "light", "strong"):
        reduce_rainbow = "auto"

    return ComicTransformConfig(
        crop_margins=crop_margins,
        fit_screen=fit_screen,
        screen_width=max(64, screen_w),
        screen_height=max(64, screen_h),
        rtl=bool(rtl),
        spread_mode=spread_mode,
        webtoon_mode=webtoon_mode,
        image_color_profile=str(image_color_profile or "none").strip() or "none",
        jpeg_quality=max(40, min(100, int(jpeg_quality or 95))),
        custom_profile=custom_profile,
        reduce_rainbow=reduce_rainbow,
    )


def open_comic_image_safely(raw_bytes: bytes, *, allow_tall_webtoon: bool = True):
    """
    Безопасно открывает страницу комикса в Pillow.
    Для узких вертикальных webtoon-лент (ширина <= 2560 и высота >= 2*ширины) допускает
    расширенный лимит до 80 МП; для обычных изображений действует стандартный лимит 40 МП.
    """
    if not HAS_PIL or Image is None or not raw_bytes:
        return None
    img = Image.open(io.BytesIO(raw_bytes))
    try:
        w, h = img.size
        pixels = w * h
        if w <= 0 or h <= 0:
            raise ValueError(f"Invalid image dimensions: {w}x{h}")
        is_tall = allow_tall_webtoon and w <= MAX_WEBTOON_STRIP_WIDTH and h >= (w * 2)
        limit = MAX_WEBTOON_IMAGE_PIXELS if is_tall else MAX_OPTIMIZE_IMAGE_PIXELS
        if pixels > limit:
            raise ValueError(f"Image dimensions ({w}x{h}) exceed safety limit")
        img.load()
        return img
    except Exception:
        img.close()
        raise


def normalize_comic_image_mode(img):
    """Приводит изображение к безопасному режиму RGB/L (убирая прозрачность на белый фон)."""
    if img.mode == "L":
        return img
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        bg = Image.new("RGB", rgba.size, (255, 255, 255))
        bg.paste(rgba, mask=rgba.split()[-1])
        return bg
    if img.mode != "RGB":
        return img.convert("RGB")
    return img


def trim_page_margins(
    img,
    *,
    tolerance: int = 18,
    pad_px: int = 4,
    min_keep_ratio: float = 0.25,
):
    """Аккуратно обрезает однородные поля (белые/чёрные/цветные) вокруг страницы комикса."""
    if not HAS_PIL or Image is None or ImageChops is None or img is None:
        return img
    w, h = img.size
    if w < 32 or h < 32:
        return img

    work = img.convert("RGB") if img.mode != "RGB" else img
    corners = (
        work.getpixel((0, 0)),
        work.getpixel((w - 1, 0)),
        work.getpixel((0, h - 1)),
        work.getpixel((w - 1, h - 1)),
    )
    bg_color = tuple(int(round(sum(c[i] for c in corners) / 4.0)) for i in range(3))
    bg = Image.new("RGB", (w, h), bg_color)
    diff = ImageChops.difference(work, bg).convert("L")
    tol = max(0, min(255, int(tolerance)))
    mask = diff.point(lambda p: 255 if p > tol else 0)
    bbox = mask.getbbox()
    if not bbox:
        return img

    left, top, right, bottom = bbox
    pad = max(0, int(pad_px))
    left = max(0, left - pad)
    top = max(0, top - pad)
    right = min(w, right + pad)
    bottom = min(h, bottom + pad)

    new_w = right - left
    new_h = bottom - top
    if new_w < w * min_keep_ratio or new_h < h * min_keep_ratio:
        return img
    if left < 2 and top < 2 and (w - right) < 2 and (h - bottom) < 2:
        return img
    return img.crop((left, top, right, bottom))


def fit_image_to_screen(img, max_width: int, max_height: int):
    """Уменьшает страницу комикса под экран ридера с сохранением пропорций (без апскейла)."""
    if not HAS_PIL or Image is None or img is None:
        return img
    try:
        mw = int(max_width)
        mh = int(max_height)
    except (TypeError, ValueError):
        return img
    if mw <= 0 or mh <= 0:
        return img
    w, h = img.size
    if w <= mw and h <= mh:
        return img
    scale = min(mw / float(w), mh / float(h))
    new_w = max(1, int(round(w * scale)))
    new_h = max(1, int(round(h * scale)))
    resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS", 1)
    return img.resize((new_w, new_h), resample)


def is_double_spread(width: int, height: int, *, threshold: float = SPREAD_ASPECT_THRESHOLD) -> bool:
    """Определяет, является ли изображение двойным альбомным разворотом."""
    return width > 0 and height > 0 and (width / float(height)) >= float(threshold)


def is_webtoon_strip(
    width: int,
    height: int,
    *,
    mode: str = "auto",
    threshold: float = WEBTOON_ASPECT_THRESHOLD,
) -> bool:
    """Определяет, нужно ли нарезать изображение как вертикальную webtoon-ленту."""
    m = normalize_webtoon_mode(mode)
    if m == "off" or width <= 0 or height <= 0:
        return False
    aspect = height / float(width)
    if m == "force":
        return aspect > 1.35
    return aspect >= float(threshold)


def find_spread_split_x(img, *, search_ratio: float = 0.03) -> int:
    """Находит оптимальную вертикальную линию разреза разворота вблизи центра (±3%)."""
    w, h = img.size
    mid = w // 2
    if w < 16 or h < 16:
        return mid

    delta = max(1, min(mid - 1, int(round(w * max(0.0, float(search_ratio))))))
    probe_h = min(h, 256)
    gray = img.convert("L")
    try:
        if probe_h < h:
            resample = getattr(getattr(Image, "Resampling", Image), "BILINEAR", 2)
            probe = gray.resize((w, probe_h), resample)
        else:
            probe = gray
        raw = probe.tobytes()
        best_x = mid
        best_score = float("inf")
        for x in range(mid - delta, mid + delta + 1):
            col = raw[x::w]
            n = len(col)
            if n <= 0:
                continue
            mean = sum(col) / float(n)
            var = sum((v - mean) ** 2 for v in col) / float(n)
            # Небольшой приоритет центру при равной однородности
            center_penalty = abs(x - mid) * 0.25
            score = var + center_penalty
            if score < best_score:
                best_score = score
                best_x = x
        if probe is not gray:
            probe.close()
        return best_x
    finally:
        gray.close()


def split_spread_image(img, *, rtl: bool = False) -> list:
    """Делит двойной разворот на две страницы с учётом направления чтения (LTR / RTL)."""
    w, h = img.size
    split_x = find_spread_split_x(img)
    left = img.crop((0, 0, split_x, h))
    right = img.crop((split_x, 0, w, h))
    return [right, left] if rtl else [left, right]


def rotate_spread_image(img):
    """Поворачивает альбомный разворот на 90° для чтения во весь портретный экран ридера."""
    transpose_enum = getattr(Image, "Transpose", Image)
    rot_270 = getattr(transpose_enum, "ROTATE_270", 4)
    return img.transpose(rot_270)


def can_merge_portrait_pages(size_a: tuple[int, int], size_b: tuple[int, int]) -> bool:
    """Проверяет, можно ли безопасно склеить две соседние портретные страницы в один разворот."""
    wa, ha = size_a
    wb, hb = size_b
    if wa <= 0 or ha <= 0 or wb <= 0 or hb <= 0:
        return False
    ar_a = ha / float(wa)
    ar_b = hb / float(wb)
    if ar_a < 1.05 or ar_b < 1.05:
        return False
    if ar_a >= WEBTOON_ASPECT_THRESHOLD or ar_b >= WEBTOON_ASPECT_THRESHOLD:
        return False
    ratio_diff = max(ar_a, ar_b) / min(ar_a, ar_b)
    return ratio_diff <= 1.35


def merge_portrait_pages(img_a, img_b, *, rtl: bool = False):
    """Склеивает две портретные страницы рядом (для планшетов в альбомной ориентации)."""
    a = normalize_comic_image_mode(img_a)
    b = normalize_comic_image_mode(img_b)
    target_h = min(a.height, b.height)
    resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS", 1)

    def _match_height(im):
        if im.height == target_h:
            return im
        new_w = max(1, int(round(im.width * (target_h / float(im.height)))))
        return im.resize((new_w, target_h), resample)

    a_fit = _match_height(a)
    b_fit = _match_height(b)
    left_im, right_im = (b_fit, a_fit) if rtl else (a_fit, b_fit)
    mode = "L" if (left_im.mode == "L" and right_im.mode == "L") else "RGB"
    bg_val = 255 if mode == "L" else (255, 255, 255)
    merged = Image.new(mode, (left_im.width + right_im.width, target_h), bg_val)
    merged.paste(left_im if left_im.mode == mode else left_im.convert(mode), (0, 0))
    merged.paste(right_im if right_im.mode == mode else right_im.convert(mode), (left_im.width, 0))
    for tmp, orig in ((a_fit, img_a), (b_fit, img_b), (a, img_a), (b, img_b)):
        if tmp is not orig and tmp is not left_im and tmp is not right_im:
            try:
                tmp.close()
            except Exception:
                pass
    if a_fit is not img_a and a_fit is not a:
        try:
            a_fit.close()
        except Exception:
            pass
    if b_fit is not img_b and b_fit is not b:
        try:
            b_fit.close()
        except Exception:
            pass
    return merged


def slice_webtoon_strip(
    img,
    *,
    screen_width: int = 1264,
    screen_height: int = 1680,
    min_slice_ratio: float = 0.35,
    overlap_ratio: float = 0.05,
    gutter_range_tol: int = 14,
) -> list:
    """
    Умно нарезает вертикальную webtoon-ленту на отдельные экранные страницы.
    Ищет однородные горизонтальные межпанельные промежутки (gutter) вокруг целевой высоты
    экрана; если чистого промежутка нет, режет с небольшим перекрытием, чтобы не терять кадр.
    """
    w, h = img.size
    sw = max(64, int(screen_width or 1264))
    sh = max(64, int(screen_height or 1680))
    target_h = max(64, int(round(w * (sh / float(sw)))))
    if h <= int(round(target_h * 1.15)):
        return [img.copy()]

    probe_w = min(w, 128)
    gray = img.convert("L")
    try:
        if probe_w < w:
            resample = getattr(getattr(Image, "Resampling", Image), "BILINEAR", 2)
            probe = gray.resize((probe_w, h), resample)
        else:
            probe = gray
        raw = probe.tobytes()
        # Помечаем строки с почти однородным цветом как кандидаты в межпанельный промежуток
        is_uniform = bytearray(h)
        for y in range(h):
            row = raw[y * probe_w : (y + 1) * probe_w]
            if (max(row) - min(row)) <= gutter_range_tol:
                is_uniform[y] = 1
        if probe is not gray:
            probe.close()
    finally:
        gray.close()

    slices = []
    y = 0
    min_step = max(32, int(round(target_h * min_slice_ratio)))
    overlap_px = max(0, int(round(target_h * overlap_ratio)))

    while y < h:
        remaining = h - y
        if remaining <= int(round(target_h * 1.15)):
            slices.append(img.crop((0, y, w, h)))
            break

        y_ideal = y + target_h
        win_lo = max(y + min_step, int(round(y_ideal - target_h * 0.25)))
        win_hi = min(h - min_step, int(round(y_ideal + target_h * 0.15)))
        if win_hi < win_lo:
            win_lo = max(y + min_step, min(h - 1, y_ideal))
            win_hi = win_lo

        best_cut: int | None = None
        best_rank: tuple[int, int] | None = None
        run_start: int | None = None

        for row_y in range(win_lo, win_hi + 2):
            in_run = row_y <= win_hi and bool(is_uniform[row_y])
            if in_run and run_start is None:
                run_start = row_y
            elif not in_run and run_start is not None:
                run_end = row_y - 1
                run_len = run_end - run_start + 1
                center = (run_start + run_end) // 2
                dist = abs(center - y_ideal)
                # Предпочитаем самый широкий чистый промежуток, при равенстве — ближайший к y_ideal
                rank = (run_len, -dist)
                if best_rank is None or rank > best_rank:
                    best_rank = rank
                    best_cut = center
                run_start = None

        if best_cut is not None and best_cut > y:
            slices.append(img.crop((0, y, w, best_cut)))
            y = best_cut
        else:
            cut_y = min(h, y_ideal)
            slices.append(img.crop((0, y, w, cut_y)))
            next_y = cut_y - overlap_px
            y = next_y if next_y > y else cut_y

    return slices


def _encode_jpeg_bytes(img, quality: int = 92) -> bytes:
    buf = io.BytesIO()
    q = max(40, min(100, int(quality)))
    img.save(buf, format="JPEG", quality=q, optimize=True)
    return buf.getvalue()


def _finalize_single_pil_page(img, config: ComicTransformConfig) -> tuple[bytes, str, int, int]:
    """Применяет обрезку полей, масштаб под экран и E Ink-оптимизацию к одной PIL-странице."""
    work = img

    def _swap(cur, nxt):
        if nxt is not cur and cur is not img:
            try:
                cur.close()
            except Exception:
                pass
        return nxt

    try:
        work = _swap(work, normalize_comic_image_mode(work))
        if config.crop_margins:
            work = _swap(work, trim_page_margins(work))
        if config.fit_screen:
            work = _swap(work, fit_image_to_screen(work, config.screen_width, config.screen_height))

        w, h = work.size
        encoded = _encode_jpeg_bytes(work, quality=config.jpeg_quality)
    finally:
        if work is not img:
            try:
                work.close()
            except Exception:
                pass

    rr = str(config.reduce_rainbow or "off").strip().lower()
    has_opt = bool(
        (config.image_color_profile and config.image_color_profile != "none")
        or config.custom_profile
        or rr in ("light", "strong")
    )
    if has_opt:
        out_bytes, out_mime = optimize_image_bytes(
            encoded,
            mime="image/jpeg",
            profile_id=config.image_color_profile,
            jpeg_quality=config.jpeg_quality,
            custom_profile=config.custom_profile,
            fast_encode=True,
            reduce_rainbow=rr,
        )
        return out_bytes, out_mime, w, h

    return encoded, "image/jpeg", w, h


def _prepare_pil_page(raw_bytes: bytes):
    img = open_comic_image_safely(raw_bytes, allow_tall_webtoon=True)
    if img is None:
        return None
    if ImageOps is not None:
        try:
            transposed = ImageOps.exif_transpose(img)
            if transposed is not img:
                img.close()
                img = transposed
        except Exception:
            pass
    norm = normalize_comic_image_mode(img)
    if norm is not img:
        img.close()
        img = norm
    return img


def transform_comic_page(
    raw_bytes: bytes,
    config: ComicTransformConfig,
    *,
    is_cover: bool = False,
) -> list[tuple[bytes, str, int, int]]:
    """
    Обрабатывает одну исходную страницу комикса и возвращает список из 1..N итоговых страниц
    (bytes, mime, width, height) с учётом разворотов, webtoon-нарезки, обрезки полей и E Ink.
    """
    img = _prepare_pil_page(raw_bytes)
    if img is None:
        raise RuntimeError("Не удалось открыть изображение страницы комикса")

    derived: list = []
    try:
        w, h = img.size
        if not is_cover and is_webtoon_strip(w, h, mode=config.webtoon_mode):
            derived = slice_webtoon_strip(
                img,
                screen_width=config.screen_width,
                screen_height=config.screen_height,
            )
        elif not is_cover and is_double_spread(w, h):
            sm = normalize_spread_mode(config.spread_mode)
            if sm == "split":
                derived = split_spread_image(img, rtl=config.rtl)
            elif sm == "rotate":
                derived = [rotate_spread_image(img)]
            elif sm == "split_and_keep":
                derived = [rotate_spread_image(img), *split_spread_image(img, rtl=config.rtl)]
            else:
                derived = [img]
        else:
            derived = [img]

        results: list[tuple[bytes, str, int, int]] = []
        for piece in derived:
            results.append(_finalize_single_pil_page(piece, config))
        return results
    finally:
        for piece in derived:
            if piece is not img:
                try:
                    piece.close()
                except Exception:
                    pass
        try:
            img.close()
        except Exception:
            pass


def transform_comic_pages_sequence(
    indexed_raw_pages: Iterable[tuple[int, bytes]],
    config: ComicTransformConfig,
    *,
    front_cover_idx: int = 0,
    cancel_event=None,
) -> Iterator[tuple[tuple[int, ...], list[tuple[bytes, str, int, int]]]]:
    """
    Потоково преобразует последовательность (source_idx, raw_bytes) в (source_indices, output_pages).
    Поддерживает все режимы, включая склейку соседних портретных страниц (spread_mode='merge').
    """
    spread_mode = normalize_spread_mode(config.spread_mode)
    pending: tuple[int, Any] | None = None

    def _flush_pending():
        nonlocal pending
        if pending is None:
            return None
        p_idx, p_img = pending
        pending = None
        try:
            return (p_idx,), [_finalize_single_pil_page(p_img, config)]
        finally:
            try:
                p_img.close()
            except Exception:
                pass

    try:
        for src_idx, raw_bytes in indexed_raw_pages:
            if cancel_event is not None and cancel_event.is_set():
                raise ConversionCancelledError("Conversion cancelled")

            is_cover = src_idx == front_cover_idx
            if spread_mode != "merge":
                yield (src_idx,), transform_comic_page(raw_bytes, config, is_cover=is_cover)
                continue

            img = _prepare_pil_page(raw_bytes)
            if img is None:
                raise RuntimeError("Не удалось открыть изображение страницы комикса")

            w, h = img.size
            eligible_for_merge = (
                not is_cover
                and not is_double_spread(w, h)
                and not is_webtoon_strip(w, h, mode=config.webtoon_mode)
                and (h / float(max(1, w))) >= 1.05
            )
            if not eligible_for_merge:
                flushed = _flush_pending()
                if flushed is not None:
                    yield flushed
                try:
                    if not is_cover and is_webtoon_strip(w, h, mode=config.webtoon_mode):
                        pieces = slice_webtoon_strip(
                            img,
                            screen_width=config.screen_width,
                            screen_height=config.screen_height,
                        )
                        try:
                            yield (src_idx,), [_finalize_single_pil_page(p, config) for p in pieces]
                        finally:
                            for p in pieces:
                                try:
                                    p.close()
                                except Exception:
                                    pass
                    else:
                        yield (src_idx,), [_finalize_single_pil_page(img, config)]
                finally:
                    try:
                        img.close()
                    except Exception:
                        pass
                continue

            if pending is None:
                pending = (src_idx, img)
                continue

            prev_idx, prev_img = pending
            if can_merge_portrait_pages(prev_img.size, img.size):
                pending = None
                merged = None
                try:
                    merged = merge_portrait_pages(prev_img, img, rtl=config.rtl)
                    yield (prev_idx, src_idx), [_finalize_single_pil_page(merged, config)]
                finally:
                    if merged is not None:
                        try:
                            merged.close()
                        except Exception:
                            pass
                    for im in (prev_img, img):
                        try:
                            im.close()
                        except Exception:
                            pass
            else:
                flushed = _flush_pending()
                if flushed is not None:
                    yield flushed
                pending = (src_idx, img)

        flushed = _flush_pending()
        if flushed is not None:
            yield flushed
    finally:
        if pending is not None:
            try:
                pending[1].close()
            except Exception:
                pass
            pending = None


def remap_bookmarks(
    bookmarks: Iterable[tuple[int, str]] | None,
    source_to_output_index: Mapping[int, int],
    total_output_pages: int,
) -> list[tuple[int, str]]:
    """Пересчитывает закладки глав из индексов исходных страниц в индексы итоговых страниц."""
    if not bookmarks or total_output_pages <= 0:
        return []
    remapped: list[tuple[int, str]] = []
    seen_out: set[int] = set()
    for raw_idx, raw_label in bookmarks:
        try:
            src_idx = int(raw_idx)
        except (TypeError, ValueError):
            continue
        label = str(raw_label or "").strip()
        if not label:
            continue
        out_idx = source_to_output_index.get(src_idx)
        if out_idx is None:
            continue
        if 0 <= out_idx < total_output_pages and out_idx not in seen_out:
            seen_out.add(out_idx)
            remapped.append((out_idx, label))
    return remapped
