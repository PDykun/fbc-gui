"""Cover Studio typography layout helpers and built-in template renderers."""

from __future__ import annotations

import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from core.cover_studio_models import (
    _CANVAS_H,
    _CANVAS_W,
    CoverMetadata,
    CoverPalette,
    CoverSpec,
    _auto_contrast_fg,
    _blend_hex,
)

# Short prepositions/conjunctions that should stay attached to the next word
_NO_ORPHAN_WORDS = frozenset({
    "а", "в", "и", "к", "о", "с", "у", "я", "во", "до", "за", "из", "ко",
    "на", "не", "ни", "но", "об", "от", "по", "со", "то",
    "a", "an", "at", "by", "in", "of", "on", "or", "to", "the",
})


def _load_font(font_path: Path | None, size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    if font_path is not None:
        try:
            return ImageFont.truetype(str(font_path), size=size)
        except OSError:
            pass
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _text_width(draw: ImageDraw.ImageDraw, text: str, font: Any) -> float:
    if not text:
        return 0.0
    bbox = draw.textbbox((0, 0), text, font=font)
    return float(bbox[2] - bbox[0])


def _line_height(draw: ImageDraw.ImageDraw, font: Any) -> float:
    bbox = draw.textbbox((0, 0), "АБВГДЙЁjg", font=font)
    return max(12.0, float(bbox[3] - bbox[1]))


def _break_long_word(
    draw: ImageDraw.ImageDraw,
    word: str,
    font: Any,
    max_width: float,
) -> list[str]:
    """Split an overlong word so every chunk fits within max_width."""
    chunks: list[str] = []
    current = ""
    for ch in word:
        candidate = current + ch
        if current and _text_width(draw, candidate, font) > max_width:
            chunks.append(current)
            current = ch
        else:
            current = candidate
    if current:
        chunks.append(current)
    return chunks or [word]


def wrap_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: Any,
    max_width: float,
) -> list[str]:
    """Word-wrap text within max_width while avoiding hanging short prepositions."""
    cleaned = re.sub(r"\s+", " ", (text or "").strip())
    if not cleaned:
        return []

    raw_words = cleaned.split(" ")
    words: list[str] = []
    for word in raw_words:
        if _text_width(draw, word, font) > max_width:
            words.extend(_break_long_word(draw, word, font, max_width))
        else:
            words.append(word)

    lines: list[str] = []
    current_words: list[str] = []

    for word in words:
        candidate = " ".join(current_words + [word])
        if not current_words or _text_width(draw, candidate, font) <= max_width:
            current_words.append(word)
        else:
            if len(current_words) > 1 and current_words[-1].lower().strip("«\"(") in _NO_ORPHAN_WORDS:
                orphan = current_words.pop()
                lines.append(" ".join(current_words))
                moved = f"{orphan} {word}"
                if _text_width(draw, moved, font) <= max_width:
                    current_words = [orphan, word]
                else:
                    lines.append(orphan)
                    current_words = [word]
            else:
                lines.append(" ".join(current_words))
                current_words = [word]

    if current_words:
        lines.append(" ".join(current_words))
    return lines


def _truncate_last_line(
    draw: ImageDraw.ImageDraw,
    line: str,
    font: Any,
    max_width: float,
) -> str:
    ellipsis = "…"
    trimmed = line.rstrip(" .,;:-")
    while trimmed and _text_width(draw, trimmed + ellipsis, font) > max_width:
        trimmed = trimmed[:-1].rstrip()
    return (trimmed + ellipsis) if trimmed else ellipsis


def fit_text_block(
    draw: ImageDraw.ImageDraw,
    text: str,
    font_path: Path | None,
    *,
    max_width: float,
    max_height: float,
    max_size: int,
    min_size: int,
    max_lines: int = 5,
    line_spacing: float = 1.22,
) -> tuple[Any, list[str], float]:
    """Scale font down from max_size to min_size until wrapped text fits cleanly."""
    cleaned = re.sub(r"\s+", " ", (text or "").strip())
    if not cleaned:
        font = _load_font(font_path, min_size)
        return font, [], _line_height(draw, font) * line_spacing

    for size in range(max_size, min_size - 1, -2):
        font = _load_font(font_path, size)
        lines = wrap_text(draw, cleaned, font, max_width)
        lh = _line_height(draw, font)
        step = lh * line_spacing
        total_h = lh + max(0, len(lines) - 1) * step
        if len(lines) <= max_lines and total_h <= max_height:
            return font, lines, step

    font = _load_font(font_path, min_size)
    lines = wrap_text(draw, cleaned, font, max_width)
    lh = _line_height(draw, font)
    step = lh * line_spacing
    allowed_lines = max(1, min(max_lines, int((max_height - lh) // step) + 1))
    if len(lines) > allowed_lines:
        kept = lines[:allowed_lines]
        kept[-1] = _truncate_last_line(draw, kept[-1], font, max_width)
        lines = kept
    return font, lines, step


def _draw_lines(
    draw: ImageDraw.ImageDraw,
    lines: Sequence[str],
    font: Any,
    *,
    x: float,
    y: float,
    step: float,
    color: str,
    align: str = "center",
    block_width: float = 0.0,
) -> float:
    cur_y = y
    for line in lines:
        w = _text_width(draw, line, font)
        if align == "center":
            lx = x + (block_width - w) / 2.0
        elif align == "right":
            lx = x + (block_width - w)
        else:
            lx = x
        draw.text((lx, cur_y), line, font=font, fill=color)
        cur_y += step
    return cur_y


def _format_series_label(meta: CoverMetadata, spec: CoverSpec) -> str:
    if not spec.show_series or not meta.series:
        return ""
    if spec.show_series_number and meta.series_number:
        return f"{meta.series} · № {meta.series_number}"
    return meta.series


def _draw_pill(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: Any,
    *,
    x: float,
    y: float,
    bg: str,
    fg: str,
    pad_x: int = 28,
    pad_y: int = 14,
    center_in_width: float | None = None,
) -> tuple[float, float]:
    tw = _text_width(draw, text, font)
    th = _line_height(draw, font)
    pw = tw + pad_x * 2
    ph = th + pad_y * 2
    px = x if center_in_width is None else x + (center_in_width - pw) / 2.0
    draw.rounded_rectangle(
        (px, y, px + pw, y + ph),
        radius=int(ph / 2),
        fill=bg,
    )
    draw.text((px + pad_x, y + pad_y - 2), text, font=font, fill=fg)
    return pw, ph


def _render_classic_serif(
    img: Image.Image,
    draw: ImageDraw.ImageDraw,
    meta: CoverMetadata,
    spec: CoverSpec,
    pal: CoverPalette,
    title_font_path: Path | None,
    meta_font_path: Path | None,
) -> None:
    margin = 68
    draw.rectangle((margin, margin, _CANVAS_W - margin, _CANVAS_H - margin), outline=pal.accent, width=4)
    inner = margin + 18
    draw.rectangle((inner, inner, _CANVAS_W - inner, _CANVAS_H - inner), outline=pal.accent, width=2)
    sq = 14
    for cx in (margin, _CANVAS_W - margin - sq):
        for cy in (margin, _CANVAS_H - margin - sq):
            draw.rectangle((cx, cy, cx + sq, cy + sq), fill=pal.accent)

    content_x = 136
    content_w = _CANVAS_W - content_x * 2

    if spec.show_author and meta.author:
        a_font, a_lines, a_step = fit_text_block(
            draw, meta.author.upper(), meta_font_path,
            max_width=content_w, max_height=180, max_size=44, min_size=28, max_lines=3,
        )
        _draw_lines(draw, a_lines, a_font, x=content_x, y=175, step=a_step, color=pal.fg, align="center", block_width=content_w)

    series_text = _format_series_label(meta, spec)
    subtitle_text = (spec.custom_subtitle or meta.subtitle).strip()
    has_footer = bool(series_text or (spec.show_genre_badge and meta.genre))
    title_zone_top = 460 if (spec.show_author and meta.author) else 380
    title_zone_bottom = 1280 if has_footer else 1420

    t_font, t_lines, t_step = fit_text_block(
        draw, meta.title, title_font_path,
        max_width=content_w, max_height=title_zone_bottom - title_zone_top - 120,
        max_size=108, min_size=50, max_lines=6, line_spacing=1.18,
    )
    t_block_h = len(t_lines) * t_step
    t_y = title_zone_top + max(0.0, (title_zone_bottom - title_zone_top - t_block_h) / 2.0)

    draw.line((_CANVAS_W / 2 - 90, t_y - 46, _CANVAS_W / 2 + 90, t_y - 46), fill=pal.accent, width=4)
    after_title_y = _draw_lines(draw, t_lines, t_font, x=content_x, y=t_y, step=t_step, color=pal.fg, align="center", block_width=content_w)
    draw.line((_CANVAS_W / 2 - 90, after_title_y + 26, _CANVAS_W / 2 + 90, after_title_y + 26), fill=pal.accent, width=4)

    if subtitle_text:
        s_font, s_lines, s_step = fit_text_block(
            draw, subtitle_text, meta_font_path,
            max_width=content_w, max_height=120, max_size=36, min_size=24, max_lines=2,
        )
        _draw_lines(
            draw, s_lines, s_font, x=content_x, y=after_title_y + 62, step=s_step,
            color=_blend_hex(pal.fg, pal.bg, 0.25), align="center", block_width=content_w,
        )

    footer_y = 1440.0
    if series_text:
        ser_font, ser_lines, ser_step = fit_text_block(
            draw, series_text, meta_font_path,
            max_width=content_w, max_height=140, max_size=38, min_size=26, max_lines=2,
        )
        footer_y = _draw_lines(
            draw, ser_lines, ser_font, x=content_x, y=footer_y, step=ser_step,
            color=pal.accent, align="center", block_width=content_w,
        ) + 22

    if spec.show_genre_badge and meta.genre:
        g_font = _load_font(meta_font_path, 30)
        _draw_pill(draw, meta.genre, g_font, x=content_x, y=min(footer_y, 1580.0), bg=pal.badge_bg, fg=pal.badge_fg, center_in_width=content_w)


def _render_eink_minimal(
    img: Image.Image,
    draw: ImageDraw.ImageDraw,
    meta: CoverMetadata,
    spec: CoverSpec,
    pal: CoverPalette,
    title_font_path: Path | None,
    meta_font_path: Path | None,
) -> None:
    left_x = 120
    content_w = _CANVAS_W - left_x * 2
    draw.rectangle((left_x, 110, _CANVAS_W - left_x, 126), fill=pal.accent)

    cur_y = 178.0
    if spec.show_author and meta.author:
        a_font, a_lines, a_step = fit_text_block(
            draw, meta.author.upper(), meta_font_path,
            max_width=content_w, max_height=170, max_size=46, min_size=30, max_lines=3,
        )
        cur_y = _draw_lines(draw, a_lines, a_font, x=left_x, y=cur_y, step=a_step, color=pal.fg, align="left")

    t_font, t_lines, t_step = fit_text_block(
        draw, meta.title, title_font_path,
        max_width=content_w, max_height=760, max_size=122, min_size=54,
        max_lines=6, line_spacing=1.15,
    )
    title_y = max(cur_y + 110, 460.0)
    after_title_y = _draw_lines(draw, t_lines, t_font, x=left_x, y=title_y, step=t_step, color=pal.fg, align="left")
    draw.rectangle((left_x, after_title_y + 36, _CANVAS_W - left_x, after_title_y + 42), fill=pal.accent)

    subtitle_text = (spec.custom_subtitle or meta.subtitle).strip()
    if subtitle_text:
        s_font, s_lines, s_step = fit_text_block(
            draw, subtitle_text, meta_font_path,
            max_width=content_w, max_height=130, max_size=38, min_size=26, max_lines=2,
        )
        _draw_lines(
            draw, s_lines, s_font, x=left_x, y=after_title_y + 74, step=s_step,
            color=_blend_hex(pal.fg, pal.bg, 0.28), align="left",
        )

    bottom_y = 1480.0
    series_text = _format_series_label(meta, spec)
    if series_text:
        ser_font, ser_lines, ser_step = fit_text_block(
            draw, series_text, meta_font_path,
            max_width=content_w, max_height=130, max_size=40, min_size=28, max_lines=2,
        )
        bottom_y = _draw_lines(draw, ser_lines, ser_font, x=left_x, y=bottom_y, step=ser_step, color=pal.fg, align="left") + 24

    if spec.show_genre_badge and meta.genre:
        g_font = _load_font(meta_font_path, 30)
        _draw_pill(draw, meta.genre, g_font, x=left_x, y=min(bottom_y, 1610.0), bg=pal.badge_bg, fg=pal.badge_fg)


def _render_series_edition(
    img: Image.Image,
    draw: ImageDraw.ImageDraw,
    meta: CoverMetadata,
    spec: CoverSpec,
    pal: CoverPalette,
    title_font_path: Path | None,
    meta_font_path: Path | None,
) -> None:
    band_h = 310
    band_color = _blend_hex(pal.bg, pal.accent, 0.24)
    draw.rectangle((0, 0, _CANVAS_W, band_h), fill=band_color)
    draw.rectangle((0, band_h, _CANVAS_W, band_h + 10), fill=pal.accent)

    left_x = 110
    content_w = _CANVAS_W - left_x * 2

    vol_reserve = 0
    if spec.show_series_number and meta.series_number:
        vol_text = f"#{meta.series_number}"
        v_font = _load_font(title_font_path, 66)
        vw = _text_width(draw, vol_text, v_font) + 56
        vh = 118
        vx = _CANVAS_W - left_x - vw
        vy = (band_h - vh) / 2.0
        draw.rounded_rectangle((vx, vy, vx + vw, vy + vh), radius=24, fill=pal.accent)
        draw.text((vx + 28, vy + 20), vol_text, font=v_font, fill=_auto_contrast_fg(pal.accent))
        vol_reserve = int(vw + 36)

    header_label = meta.series if (spec.show_series and meta.series) else (meta.author or "Издание")
    h_font, h_lines, h_step = fit_text_block(
        draw, header_label.upper(), meta_font_path,
        max_width=content_w - vol_reserve, max_height=200,
        max_size=46, min_size=28, max_lines=3,
    )
    h_block_h = len(h_lines) * h_step
    _draw_lines(draw, h_lines, h_font, x=left_x, y=(band_h - h_block_h) / 2.0, step=h_step, color=pal.fg, align="left")

    t_font, t_lines, t_step = fit_text_block(
        draw, meta.title, title_font_path,
        max_width=content_w, max_height=740, max_size=114, min_size=52,
        max_lines=6, line_spacing=1.16,
    )
    after_title_y = _draw_lines(draw, t_lines, t_font, x=left_x, y=450, step=t_step, color=pal.fg, align="left")

    subtitle_text = (spec.custom_subtitle or meta.subtitle).strip()
    if subtitle_text:
        s_font, s_lines, s_step = fit_text_block(
            draw, subtitle_text, meta_font_path,
            max_width=content_w, max_height=130, max_size=38, min_size=26, max_lines=2,
        )
        _draw_lines(
            draw, s_lines, s_font, x=left_x, y=after_title_y + 42, step=s_step,
            color=_blend_hex(pal.fg, pal.bg, 0.25), align="left",
        )

    footer_y = 1450.0
    if spec.show_author and meta.author and header_label != meta.author:
        a_font, a_lines, a_step = fit_text_block(
            draw, meta.author, meta_font_path,
            max_width=content_w, max_height=130, max_size=48, min_size=30, max_lines=2,
        )
        footer_y = _draw_lines(draw, a_lines, a_font, x=left_x, y=footer_y, step=a_step, color=pal.accent, align="left") + 26

    if spec.show_genre_badge and meta.genre:
        g_font = _load_font(meta_font_path, 30)
        _draw_pill(draw, meta.genre, g_font, x=left_x, y=min(footer_y, 1600.0), bg=pal.badge_bg, fg=pal.badge_fg)


def _render_modern_band(
    img: Image.Image,
    draw: ImageDraw.ImageDraw,
    meta: CoverMetadata,
    spec: CoverSpec,
    pal: CoverPalette,
    title_font_path: Path | None,
    meta_font_path: Path | None,
) -> None:
    draw.rectangle((0, 0, 34, _CANVAS_H), fill=pal.accent)
    band_top = 1190
    lower_bg = _blend_hex(pal.bg, pal.accent, 0.26)
    draw.polygon(
        [(34, band_top + 70), (_CANVAS_W, band_top), (_CANVAS_W, _CANVAS_H), (34, _CANVAS_H)],
        fill=lower_bg,
    )
    draw.line([(34, band_top + 70), (_CANVAS_W, band_top)], fill=pal.accent, width=8)

    left_x = 128
    content_w = _CANVAS_W - left_x - 100

    top_y = 140.0
    if spec.show_genre_badge and meta.genre:
        g_font = _load_font(meta_font_path, 30)
        _, ph = _draw_pill(draw, meta.genre, g_font, x=left_x, y=top_y, bg=pal.badge_bg, fg=pal.badge_fg)
        top_y += ph + 54

    if spec.show_author and meta.author:
        a_font, a_lines, a_step = fit_text_block(
            draw, meta.author, meta_font_path,
            max_width=content_w, max_height=180, max_size=48, min_size=30, max_lines=3,
        )
        top_y = _draw_lines(draw, a_lines, a_font, x=left_x, y=top_y, step=a_step, color=pal.accent, align="left") + 48

    t_font, t_lines, t_step = fit_text_block(
        draw, meta.title, title_font_path,
        max_width=content_w, max_height=max(260.0, band_top - top_y - 60),
        max_size=118, min_size=50, max_lines=6, line_spacing=1.16,
    )
    _draw_lines(draw, t_lines, t_font, x=left_x, y=top_y + 20, step=t_step, color=pal.fg, align="left")

    lower_y = band_top + 140.0
    series_text = _format_series_label(meta, spec)
    if series_text:
        ser_font, ser_lines, ser_step = fit_text_block(
            draw, series_text, meta_font_path,
            max_width=content_w, max_height=160, max_size=44, min_size=28, max_lines=2,
        )
        lower_y = _draw_lines(draw, ser_lines, ser_font, x=left_x, y=lower_y, step=ser_step, color=pal.fg, align="left") + 28

    subtitle_text = (spec.custom_subtitle or meta.subtitle).strip()
    if subtitle_text:
        s_font, s_lines, s_step = fit_text_block(
            draw, subtitle_text, meta_font_path,
            max_width=content_w, max_height=160, max_size=36, min_size=24, max_lines=3,
        )
        _draw_lines(
            draw, s_lines, s_font, x=left_x, y=lower_y, step=s_step,
            color=_blend_hex(pal.fg, lower_bg, 0.22), align="left",
        )


def _render_chronicle(
    img: Image.Image,
    draw: ImageDraw.ImageDraw,
    meta: CoverMetadata,
    spec: CoverSpec,
    pal: CoverPalette,
    title_font_path: Path | None,
    meta_font_path: Path | None,
) -> None:
    outer = 58
    draw.rectangle((outer, outer, _CANVAS_W - outer, _CANVAS_H - outer), outline=pal.accent, width=8)
    mid = outer + 20
    draw.rectangle((mid, mid, _CANVAS_W - mid, _CANVAS_H - mid), outline=pal.accent, width=2)

    for cx in (outer + 34, _CANVAS_W - outer - 34):
        for cy in (outer + 34, _CANVAS_H - outer - 34):
            r = 16
            draw.polygon([(cx, cy - r), (cx + r, cy), (cx, cy + r), (cx - r, cy)], fill=pal.accent)

    content_x = 150
    content_w = _CANVAS_W - content_x * 2

    if spec.show_author and meta.author:
        a_font, a_lines, a_step = fit_text_block(
            draw, meta.author, meta_font_path,
            max_width=content_w, max_height=170, max_size=46, min_size=30, max_lines=3,
        )
        _draw_lines(draw, a_lines, a_font, x=content_x, y=190, step=a_step, color=pal.accent, align="center", block_width=content_w)

    cx = _CANVAS_W / 2.0
    cy_top = 420.0
    draw.line((cx - 180, cy_top, cx - 26, cy_top), fill=pal.accent, width=3)
    draw.line((cx + 26, cy_top, cx + 180, cy_top), fill=pal.accent, width=3)
    draw.polygon([(cx, cy_top - 14), (cx + 14, cy_top), (cx, cy_top + 14), (cx - 14, cy_top)], fill=pal.accent)

    t_font, t_lines, t_step = fit_text_block(
        draw, meta.title, title_font_path,
        max_width=content_w, max_height=680, max_size=104, min_size=48,
        max_lines=6, line_spacing=1.22,
    )
    t_block_h = len(t_lines) * t_step
    t_y = 480.0 + max(0.0, (700.0 - t_block_h) / 2.0)
    after_title_y = _draw_lines(draw, t_lines, t_font, x=content_x, y=t_y, step=t_step, color=pal.fg, align="center", block_width=content_w)

    cy_bot = min(after_title_y + 48, 1290.0)
    draw.line((cx - 180, cy_bot, cx - 26, cy_bot), fill=pal.accent, width=3)
    draw.line((cx + 26, cy_bot, cx + 180, cy_bot), fill=pal.accent, width=3)
    draw.polygon([(cx, cy_bot - 14), (cx + 14, cy_bot), (cx, cy_bot + 14), (cx - 14, cy_bot)], fill=pal.accent)

    footer_y = 1390.0
    series_text = _format_series_label(meta, spec)
    if series_text:
        ser_font, ser_lines, ser_step = fit_text_block(
            draw, series_text, meta_font_path,
            max_width=content_w, max_height=130, max_size=38, min_size=26, max_lines=2,
        )
        footer_y = _draw_lines(draw, ser_lines, ser_font, x=content_x, y=footer_y, step=ser_step, color=pal.fg, align="center", block_width=content_w) + 22

    if spec.show_genre_badge and meta.genre:
        g_font = _load_font(meta_font_path, 30)
        _draw_pill(draw, meta.genre, g_font, x=content_x, y=min(footer_y, 1550.0), bg=pal.badge_bg, fg=pal.badge_fg, center_in_width=content_w)


def _render_illustrated_poster(
    img: Image.Image,
    draw: ImageDraw.ImageDraw,
    meta: CoverMetadata,
    spec: CoverSpec,
    pal: CoverPalette,
    title_font_path: Path | None,
    meta_font_path: Path | None,
) -> None:
    """Art-first poster layout: open upper illustration window + high-contrast lower title band."""
    margin = 84
    content_w = _CANVAS_W - margin * 2
    draw.rectangle((44, 44, _CANVAS_W - 44, _CANVAS_H - 44), outline=pal.accent, width=3)

    top_y = 82.0
    if spec.show_author and meta.author:
        a_font, a_lines, a_step = fit_text_block(
            draw, meta.author.upper(), meta_font_path,
            max_width=content_w, max_height=130, max_size=42, min_size=26, max_lines=2,
        )
        _draw_lines(
            draw, a_lines, a_font, x=margin, y=top_y, step=a_step,
            color=pal.fg, align="center", block_width=content_w,
        )

    band_top = 1120.0
    draw.line((margin, band_top, _CANVAS_W - margin, band_top), fill=pal.accent, width=4)

    cur_y = band_top + 38.0
    t_font, t_lines, t_step = fit_text_block(
        draw, meta.title, title_font_path,
        max_width=content_w, max_height=340, max_size=96, min_size=46,
        max_lines=4, line_spacing=1.14,
    )
    cur_y = _draw_lines(
        draw, t_lines, t_font, x=margin, y=cur_y, step=t_step,
        color=pal.fg, align="left", block_width=content_w,
    ) + 16.0

    subtitle_text = (spec.custom_subtitle or meta.subtitle).strip()
    if subtitle_text and cur_y < 1540.0:
        s_font, s_lines, s_step = fit_text_block(
            draw, subtitle_text, meta_font_path,
            max_width=content_w, max_height=90, max_size=34, min_size=24, max_lines=2,
        )
        cur_y = _draw_lines(
            draw, s_lines, s_font, x=margin, y=cur_y, step=s_step,
            color=_blend_hex(pal.fg, pal.bg, 0.22), align="left",
        ) + 14.0

    series_text = _format_series_label(meta, spec)
    if series_text:
        ser_font, ser_lines, ser_step = fit_text_block(
            draw, series_text, meta_font_path,
            max_width=content_w, max_height=90, max_size=36, min_size=26, max_lines=2,
        )
        cur_y = _draw_lines(
            draw, ser_lines, ser_font, x=margin, y=max(cur_y, 1560.0), step=ser_step,
            color=pal.accent, align="left",
        ) + 12.0

    if spec.show_genre_badge and meta.genre:
        g_font = _load_font(meta_font_path, 28)
        _draw_pill(
            draw, meta.genre, g_font, x=margin, y=min(cur_y, 1650.0),
            bg=pal.badge_bg, fg=pal.badge_fg,
        )


_TEMPLATE_RENDERERS = {
    "classic_serif": _render_classic_serif,
    "eink_minimal": _render_eink_minimal,
    "series_edition": _render_series_edition,
    "modern_band": _render_modern_band,
    "chronicle": _render_chronicle,
    "illustrated_poster": _render_illustrated_poster,
}
