"""Cover Studio data models, palettes, templates catalog, and color helpers."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import Any

from core.logger import get_logger

logger = get_logger("cover_studio")

# Internal render canvas (2x supersampling for crisp borders and typography)
_CANVAS_W = 1200
_CANVAS_H = 1800

_HEX_RE = re.compile(r"^#?[0-9a-fA-F]{6}$")

# Map short aliases to core.image_optimizer profile IDs
_EINK_PROFILE_ALIASES = {
    "": "none",
    "none": "none",
    "color": "none",
    "carta": "eink_bw",
    "eink_bw": "eink_bw",
    "bw16": "eink_bw_16_dither",
    "eink_bw_16_dither": "eink_bw_16_dither",
    "kaleido3": "eink_kaleido3",
    "eink_kaleido3": "eink_kaleido3",
    "gallery3": "eink_gallery3",
    "eink_gallery3": "eink_gallery3",
}


@dataclass(frozen=True)
class CoverPalette:
    """Color tokens for a Cover Studio palette."""

    id: str
    name_ru: str
    name_en: str
    bg: str
    fg: str
    accent: str
    badge_bg: str
    badge_fg: str


PALETTES: dict[str, CoverPalette] = {
    "eink_paper": CoverPalette(
        id="eink_paper",
        name_ru="Бумага E Ink",
        name_en="E Ink Paper",
        bg="#F8F6F1",
        fg="#141414",
        accent="#3B3B3B",
        badge_bg="#E6E2D8",
        badge_fg="#141414",
    ),
    "graphite": CoverPalette(
        id="graphite",
        name_ru="Графит",
        name_en="Graphite",
        bg="#1E2229",
        fg="#F3F4F6",
        accent="#60A5FA",
        badge_bg="#2C3340",
        badge_fg="#93C5FD",
    ),
    "emerald": CoverPalette(
        id="emerald",
        name_ru="Изумруд",
        name_en="Emerald",
        bg="#12352C",
        fg="#F5F0E6",
        accent="#C9A227",
        badge_bg="#1D4D40",
        badge_fg="#F3D677",
    ),
    "burgundy": CoverPalette(
        id="burgundy",
        name_ru="Бордо",
        name_en="Burgundy",
        bg="#4A1822",
        fg="#FAF3E8",
        accent="#D4AF37",
        badge_bg="#662331",
        badge_fg="#F5DA81",
    ),
    "indigo": CoverPalette(
        id="indigo",
        name_ru="Индиго",
        name_en="Indigo",
        bg="#1C2B4B",
        fg="#F4F7FC",
        accent="#7AA2F7",
        badge_bg="#293D66",
        badge_fg="#B4CBFA",
    ),
    "parchment": CoverPalette(
        id="parchment",
        name_ru="Пергамент",
        name_en="Parchment",
        bg="#EFE6D5",
        fg="#2C2218",
        accent="#8C3B2B",
        badge_bg="#E0D2BA",
        badge_fg="#6E2B1E",
    ),
    # Extended series-pool palettes for greater visual variety across cycles
    "slate_teal": CoverPalette(
        id="slate_teal",
        name_ru="Морской сланец",
        name_en="Slate Teal",
        bg="#1B3A42",
        fg="#F2F7F8",
        accent="#76C7C0",
        badge_bg="#27505A",
        badge_fg="#B5E5E0",
    ),
    "ochre_brown": CoverPalette(
        id="ochre_brown",
        name_ru="Охра",
        name_en="Ochre Brown",
        bg="#3D2B1F",
        fg="#FAF3E6",
        accent="#E0A458",
        badge_bg="#543C2C",
        badge_fg="#F3CB92",
    ),
    "plum": CoverPalette(
        id="plum",
        name_ru="Слива",
        name_en="Plum",
        bg="#3A1F3B",
        fg="#F8F1FA",
        accent="#D89CE0",
        badge_bg="#512D52",
        badge_fg="#ECC6F2",
    ),
}

SERIES_COLOR_POOL: tuple[str, ...] = (
    "graphite",
    "emerald",
    "burgundy",
    "indigo",
    "parchment",
    "slate_teal",
    "ochre_brown",
    "plum",
)

TEMPLATES: dict[str, dict[str, str]] = {
    "classic_serif": {
        "name_ru": "Классический переплёт",
        "name_en": "Classic Binding",
    },
    "eink_minimal": {
        "name_ru": "Минимализм E Ink",
        "name_en": "E Ink Minimal",
    },
    "series_edition": {
        "name_ru": "Серийное издание",
        "name_en": "Series Edition",
    },
    "modern_band": {
        "name_ru": "Современный постер",
        "name_en": "Modern Poster",
    },
    "chronicle": {
        "name_ru": "Летопись",
        "name_en": "Chronicle",
    },
    "illustrated_poster": {
        "name_ru": "Арт-постер",
        "name_en": "Art Poster",
    },
}


@dataclass(frozen=True)
class CoverMetadata:
    """Book metadata rendered onto a generated cover."""

    title: str
    author: str = ""
    series: str = ""
    series_number: str = ""
    genre: str = ""
    subtitle: str = ""
    annotation: str = ""

    @classmethod
    def from_book_data(cls, book: Any, *, lang: str = "ru") -> CoverMetadata:
        """Build CoverMetadata from an FBC GUI queue entry ``data``, ``meta`` dict, or object."""
        if isinstance(book, Mapping) and isinstance(book.get("meta"), Mapping):
            src: Any = book["meta"]
        else:
            src = book

        if isinstance(src, Mapping):
            getter = src.get
        else:
            getter = lambda key, default="": getattr(src, key, default)

        title = str(getter("title", "") or "").strip() or "Без названия"
        author = str(getter("author", "") or "").strip()
        if not author:
            first = str(getter("first", getter("author_first", "")) or "").strip()
            mid = str(getter("mid", getter("author_middle", "")) or "").strip()
            last = str(getter("last", getter("author_last", "")) or "").strip()
            author = " ".join(p for p in (first, mid, last) if p)

        series = str(getter("series", "") or "").strip()
        raw_num = getter("num", getter("series_number", getter("sequence_number", "")))
        series_number = "" if raw_num is None else str(raw_num).strip()

        raw_genre = getter("genre", getter("genres", ""))
        if isinstance(raw_genre, (list, tuple)):
            genre_code = str(raw_genre[0]).strip() if raw_genre else ""
        else:
            genre_code = str(raw_genre or "").strip()

        genre = genre_code
        if genre_code:
            try:
                from core.fb2_genres import format_genre_label  # type: ignore

                label = format_genre_label(genre_code, lang=lang)
                if label:
                    genre = label
            except Exception as e:
                logger.debug("Не удалось отформатировать жанр %r в Cover Studio: %s", genre_code, e)

        subtitle = str(getter("subtitle", "") or "").strip()
        annotation = str(getter("annotation", "") or "").strip()
        return cls(
            title=title,
            author=author,
            series=series,
            series_number=series_number,
            genre=genre,
            subtitle=subtitle,
            annotation=annotation,
        )


@dataclass(frozen=True)
class CoverSpec:
    """Serializable configuration for Cover Studio rendering."""

    template_id: str = "eink_minimal"
    palette_id: str = "auto_series"
    custom_bg: str = ""
    custom_fg: str = ""
    custom_accent: str = ""
    title_font: str = "PT Astra Serif"
    meta_font: str = "PT Astra Serif"
    show_author: bool = True
    show_series: bool = True
    show_series_number: bool = True
    show_genre_badge: bool = False
    custom_subtitle: str = ""
    eink_profile: str = "none"  # none | eink_bw | eink_bw_16_dither | eink_kaleido3 | eink_gallery3
    output_size: tuple[int, int] = (600, 900)
    output_format: str = "JPEG"  # JPEG | PNG
    jpeg_quality: int = 90
    ai_bg_cache_key: str = ""
    ai_prompt: str = ""
    ai_style: str = "auto"
    ai_scrim_strength: float = 0.55
    ai_series_tint: float = 0.15

    def to_dict(self) -> dict[str, Any]:
        """Serialize to JSON-compatible dict for presets and settings."""
        data = asdict(self)
        data["output_size"] = list(self.output_size)
        return data

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> CoverSpec:
        """Deserialize safely with defaults for unknown or missing fields."""
        if not isinstance(data, Mapping):
            return cls()
        defaults = cls()
        raw_size = data.get("output_size", defaults.output_size)
        if (
            isinstance(raw_size, (list, tuple))
            and len(raw_size) == 2
            and all(isinstance(v, (int, float)) and v >= 64 for v in raw_size)
        ):
            size = (int(raw_size[0]), int(raw_size[1]))
        else:
            size = defaults.output_size

        tpl = str(data.get("template_id", defaults.template_id))
        if tpl not in TEMPLATES:
            tpl = defaults.template_id

        fmt = str(data.get("output_format", defaults.output_format)).upper()
        if fmt not in ("JPEG", "PNG"):
            fmt = defaults.output_format

        quality = data.get("jpeg_quality", defaults.jpeg_quality)
        try:
            quality = max(50, min(100, int(quality)))
        except (TypeError, ValueError):
            quality = defaults.jpeg_quality

        raw_profile = str(data.get("eink_profile", defaults.eink_profile) or "none").strip().lower()
        profile = _EINK_PROFILE_ALIASES.get(raw_profile, raw_profile)

        try:
            scrim = max(0.0, min(0.95, float(data.get("ai_scrim_strength", defaults.ai_scrim_strength))))
        except (TypeError, ValueError):
            scrim = defaults.ai_scrim_strength

        try:
            tint = max(0.0, min(0.5, float(data.get("ai_series_tint", defaults.ai_series_tint))))
        except (TypeError, ValueError):
            tint = defaults.ai_series_tint

        return cls(
            template_id=tpl,
            palette_id=str(data.get("palette_id", defaults.palette_id)),
            custom_bg=str(data.get("custom_bg", "") or ""),
            custom_fg=str(data.get("custom_fg", "") or ""),
            custom_accent=str(data.get("custom_accent", "") or ""),
            title_font=str(data.get("title_font", defaults.title_font) or defaults.title_font),
            meta_font=str(data.get("meta_font", defaults.meta_font) or defaults.meta_font),
            show_author=bool(data.get("show_author", defaults.show_author)),
            show_series=bool(data.get("show_series", defaults.show_series)),
            show_series_number=bool(data.get("show_series_number", defaults.show_series_number)),
            show_genre_badge=bool(data.get("show_genre_badge", defaults.show_genre_badge)),
            custom_subtitle=str(data.get("custom_subtitle", "") or ""),
            eink_profile=profile,
            output_size=size,
            output_format=fmt,
            jpeg_quality=quality,
            ai_bg_cache_key=str(data.get("ai_bg_cache_key", "") or ""),
            ai_prompt=str(data.get("ai_prompt", "") or ""),
            ai_style=str(data.get("ai_style", defaults.ai_style) or defaults.ai_style),
            ai_scrim_strength=scrim,
            ai_series_tint=tint,
        )


def _normalize_hex(value: str) -> str:
    """Validate and normalize a 6-digit hex color string, or return ''."""
    cleaned = (value or "").strip()
    if not _HEX_RE.match(cleaned):
        return ""
    return "#" + cleaned.lstrip("#").upper()


def hex_to_rgb(color: str) -> tuple[int, int, int]:
    """Преобразует HEX-цвет '#RRGGBB' в кортеж (r, g, b)."""
    c = color.lstrip("#")
    return int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)


_hex_to_rgb = hex_to_rgb


def _rgb_to_hex(rgb: tuple[int, int, int]) -> str:
    return f"#{max(0, min(255, rgb[0])):02X}{max(0, min(255, rgb[1])):02X}{max(0, min(255, rgb[2])):02X}"


def _blend_hex(c1: str, c2: str, ratio: float) -> str:
    """Blend two hex colors: ratio=0 -> c1, ratio=1 -> c2."""
    r1, g1, b1 = _hex_to_rgb(c1)
    r2, g2, b2 = _hex_to_rgb(c2)
    return _rgb_to_hex((
        round(r1 + (r2 - r1) * ratio),
        round(g1 + (g2 - g1) * ratio),
        round(b1 + (b2 - b1) * ratio),
    ))


def _auto_contrast_fg(bg_hex: str) -> str:
    """Pick dark or light foreground with strong contrast against bg_hex."""
    r, g, b = _hex_to_rgb(bg_hex)
    luminance = (0.299 * r + 0.587 * g + 0.114 * b) / 255.0
    return "#141414" if luminance > 0.52 else "#F5F5F5"


def resolve_palette(spec: CoverSpec, series: str = "") -> CoverPalette:
    """Resolve effective CoverPalette, handling auto_series and custom hex overrides."""
    if spec.palette_id == "auto_series":
        norm_series = re.sub(r"\s+", " ", (series or "").strip().lower())
        if norm_series:
            digest = hashlib.sha256(norm_series.encode("utf-8")).digest()
            idx = int.from_bytes(digest[:4], "big") % len(SERIES_COLOR_POOL)
            base = PALETTES[SERIES_COLOR_POOL[idx]]
        else:
            base = PALETTES["eink_paper"]
    else:
        base = PALETTES.get(spec.palette_id, PALETTES["eink_paper"])

    c_bg = _normalize_hex(spec.custom_bg)
    c_fg = _normalize_hex(spec.custom_fg)
    c_acc = _normalize_hex(spec.custom_accent)

    if not (c_bg or c_fg or c_acc):
        return base

    bg = c_bg or base.bg
    fg = c_fg or (_auto_contrast_fg(bg) if c_bg else base.fg)
    accent = c_acc or base.accent
    badge_bg = _blend_hex(bg, accent, 0.22)
    badge_fg = _auto_contrast_fg(badge_bg)
    return CoverPalette(
        id=f"{base.id}_custom",
        name_ru=base.name_ru,
        name_en=base.name_en,
        bg=bg,
        fg=fg,
        accent=accent,
        badge_bg=badge_bg,
        badge_fg=badge_fg,
    )
