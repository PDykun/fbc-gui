"""WCAG 2.1 luminance, protective gradient scrim, and E Ink Contrast Guard for AI cover backgrounds."""

from __future__ import annotations

from typing import Any

from PIL import Image, ImageOps


def relative_luminance(rgb: tuple[int, int, int]) -> float:
    """Compute WCAG 2.1 relative luminance in [0.0, 1.0]."""
    channels = []
    for val in rgb:
        s = max(0.0, min(1.0, val / 255.0))
        channels.append(s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4)
    return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]


def contrast_ratio(rgb1: tuple[int, int, int], rgb2: tuple[int, int, int]) -> float:
    """Compute WCAG 2.1 contrast ratio in [1.0, 21.0]."""
    l1 = relative_luminance(rgb1)
    l2 = relative_luminance(rgb2)
    hi, lo = (l1, l2) if l1 >= l2 else (l2, l1)
    return (hi + 0.05) / (lo + 0.05)


def _build_scrim_overlay(
    size: tuple[int, int],
    scrim_rgb: tuple[int, int, int],
    strength: float,
    *,
    mode: str = "full",
) -> Image.Image:
    """Build an RGBA gradient scrim image protecting typography zones."""
    w, h = size
    s = max(0.0, min(0.95, float(strength)))
    # Build 1xH vertical gradient strip and stretch horizontally (fast, zero numpy)
    strip = Image.new("RGBA", (1, h))
    px = strip.load()
    r, g, b = scrim_rgb
    for y in range(h):
        t = y / max(1, h - 1)
        if mode == "poster":
            # Showcase artwork in top 54%, smooth ramp, solid protective band at bottom 38%
            if t < 0.14:
                # Subtle top header scrim for author/genre
                a = s * 0.55 * (1.0 - t / 0.14)
            elif t < 0.50:
                a = 0.0
            elif t < 0.64:
                frac = (t - 0.50) / 0.14
                a = s * (frac * frac * (3.0 - 2.0 * frac))
            else:
                a = min(0.96, s * 1.08)
        else:
            # Full-cover protective scrim: slightly denser at top/bottom typography bands
            edge_boost = 0.12 * (abs(t - 0.5) * 2.0)
            a = min(0.95, s + edge_boost * (1.0 - s))
        px[0, y] = (r, g, b, int(round(max(0.0, min(1.0, a)) * 255)))
    return strip.resize((w, h), Image.Resampling.NEAREST)


def _worst_zone_contrast(
    canvas: Image.Image,
    fg_rgb: tuple[int, int, int],
    *,
    is_dark_scrim: bool,
    mode: str = "full",
) -> float:
    """Estimate worst-case (85th/15th percentile) contrast in typography zones."""
    w, h = canvas.size
    if mode == "poster":
        zones = [(int(w * 0.08), int(h * 0.66), int(w * 0.92), int(h * 0.95))]
    else:
        zones = [
            (int(w * 0.10), int(h * 0.09), int(w * 0.90), int(h * 0.24)),
            (int(w * 0.10), int(h * 0.26), int(w * 0.90), int(h * 0.72)),
            (int(w * 0.10), int(h * 0.76), int(w * 0.90), int(h * 0.92)),
        ]
    fg_lum = relative_luminance(fg_rgb)
    worst = 21.0
    for box in zones:
        crop = canvas.crop(box).resize((48, 24), Image.Resampling.BILINEAR)
        pixels = list(crop.getdata())
        if not pixels:
            continue
        lums = sorted(relative_luminance(p[:3]) for p in pixels)
        # On dark scrim with light text, bright spots hurt contrast (85th percentile);
        # on light scrim with dark text, dark spots hurt contrast (15th percentile).
        idx = int(len(lums) * (0.85 if is_dark_scrim else 0.15))
        idx = max(0, min(len(lums) - 1, idx))
        bg_lum = lums[idx]
        hi, lo = (fg_lum, bg_lum) if fg_lum >= bg_lum else (bg_lum, fg_lum)
        ratio = (hi + 0.05) / (lo + 0.05)
        if ratio < worst:
            worst = ratio
    return worst


def compose_ai_background_canvas(
    bg_image: Image.Image,
    pal: Any,
    *,
    canvas_size: tuple[int, int] = (1200, 1800),
    scrim_strength: float = 0.55,
    series_tint: float = 0.15,
    auto_contrast: bool = True,
    scrim_mode: str = "full",
    min_contrast: float = 7.0,
) -> tuple[Image.Image, Any]:
    """Compose AI background with series tint, protective scrim, and E Ink Contrast Guard.

    Returns ``(rgb_canvas, adjusted_palette)`` ensuring readable typography contrast.
    """
    from core.cover_studio import CoverPalette, hex_to_rgb

    fitted = ImageOps.fit(
        bg_image.convert("RGB"),
        canvas_size,
        method=Image.Resampling.LANCZOS,
    )

    tint = max(0.0, min(0.5, float(series_tint)))
    bg_rgb = hex_to_rgb(pal.bg)
    if tint > 0.0:
        solid = Image.new("RGB", canvas_size, color=bg_rgb)
        fitted = Image.blend(fitted, solid, tint)

    # Choose dark or light scrim aligned with palette mood (dark scrim is most universal over art)
    pal_lum = relative_luminance(bg_rgb)
    is_dark_scrim = pal_lum <= 0.42
    scrim_rgb = (14, 17, 23) if is_dark_scrim else (248, 246, 241)
    fg_hex = "#F5F5F5" if is_dark_scrim else "#141414"
    fg_rgb = hex_to_rgb(fg_hex)

    strength = max(0.0, min(0.95, float(scrim_strength)))
    base_rgba = fitted.convert("RGBA")

    composed = fitted
    for _ in range(10):
        overlay = _build_scrim_overlay(canvas_size, scrim_rgb, strength, mode=scrim_mode)
        composed = Image.alpha_composite(base_rgba, overlay).convert("RGB")
        if not auto_contrast:
            break
        ratio = _worst_zone_contrast(composed, fg_rgb, is_dark_scrim=is_dark_scrim, mode=scrim_mode)
        if ratio >= min_contrast or strength >= 0.94:
            break
        strength = min(0.94, strength + 0.08)

    # Ensure accent also has decent contrast against scrim
    acc_rgb = hex_to_rgb(pal.accent)
    accent_hex = pal.accent
    if contrast_ratio(acc_rgb, scrim_rgb) < 4.5:
        accent_hex = "#E5C158" if is_dark_scrim else "#3B3B3B"

    badge_bg = "#1E2430" if is_dark_scrim else "#E6E2D8"
    badge_fg = "#F5F5F5" if is_dark_scrim else "#141414"

    guarded_pal = CoverPalette(
        id=f"{pal.id}_ai",
        name_ru=pal.name_ru,
        name_en=pal.name_en,
        bg="#0E1117" if is_dark_scrim else "#F8F6F1",
        fg=fg_hex,
        accent=accent_hex,
        badge_bg=badge_bg,
        badge_fg=badge_fg,
    )
    return composed, guarded_pal
