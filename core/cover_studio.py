"""Cover Studio — local typographic e-book cover generator for FBC GUI.

Renders high-resolution (2x supersampled) typographic covers using Pillow and
fonts from the application ``fonts/`` directory, with deterministic per-series
color palettes, 6 built-in templates, smart Cyrillic/Latin text wrapping, and
integration with ``core/image_optimizer.py`` E Ink display profiles.
"""

from __future__ import annotations

import io
import os
import re
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageEnhance, ImageOps

from core.cover_studio_models import (
    _CANVAS_H,
    _CANVAS_W,
    _EINK_PROFILE_ALIASES,
    PALETTES,
    SERIES_COLOR_POOL,
    TEMPLATES,
    CoverMetadata,
    CoverPalette,
    CoverSpec,
    hex_to_rgb,
    resolve_palette,
)
from core.cover_studio_templates import (
    _TEMPLATE_RENDERERS,
    _render_eink_minimal,
    fit_text_block,
    wrap_text,
)
from core.logger import get_logger

logger = get_logger("cover_studio")

__all__ = [
    "CoverMetadata",
    "CoverPalette",
    "CoverSpec",
    "PALETTES",
    "SERIES_COLOR_POOL",
    "TEMPLATES",
    "apply_eink_profile",
    "discover_available_fonts",
    "fit_text_block",
    "hex_to_rgb",
    "render_cover_bytes",
    "render_cover_image",
    "render_cover_preview_pair",
    "render_template_thumbnail",
    "resolve_font_path",
    "resolve_palette",
    "wrap_text",
]


def _default_fonts_dir() -> Path:
    if getattr(sys, "frozen", False):
        from core.app_identity import USER_DATA_DIR_NAME

        candidates: list[Path] = []
        if sys.platform == "darwin":
            user_data_dir = Path.home() / "Library" / "Application Support" / USER_DATA_DIR_NAME
        elif os.name == "nt":
            appdata = os.environ.get("APPDATA") or str(Path.home())
            user_data_dir = Path(appdata) / USER_DATA_DIR_NAME
        else:
            user_data_dir = Path.home() / ".config" / USER_DATA_DIR_NAME
        candidates.append(user_data_dir / "fonts")

        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            candidates.append(Path(meipass) / "fonts")
        candidates.append(Path(sys.executable).resolve().parent / "fonts")

        for cand in candidates:
            if cand.is_dir():
                return cand
        return candidates[0]
    return Path(__file__).resolve().parent.parent / "fonts"


def discover_available_fonts(fonts_dir: Path | str | None = None) -> list[str]:
    """Return deduplicated human-readable font family names discovered in ``fonts/``."""
    directory = Path(fonts_dir) if fonts_dir is not None else _default_fonts_dir()
    families: list[str] = []
    seen: set[str] = set()

    if directory.is_dir():
        for p in sorted(directory.iterdir()):
            if not p.is_file() or p.suffix.lower() not in (".ttf", ".otf"):
                continue
            # Skip Church Slavonic decorative fonts that lack modern Russian Cyrillic glyphs
            if "pomorsky" in p.stem.lower():
                continue
            stem = re.sub(
                r"[-_ ]?(regular|bold|italic|bolditalic|medium|semibold|light)$",
                "",
                p.stem,
                flags=re.IGNORECASE,
            )
            label = re.sub(r"[-_]+", " ", stem).strip() or p.stem
            key = label.lower()
            if key not in seen:
                seen.add(key)
                families.append(label)

    if not families:
        families = ["PT Astra Serif"]
    return families


def _system_font_candidates(bold: bool = False, serif: bool = True) -> list[Path]:
    """Return common cross-platform system font paths supporting Cyrillic & Latin."""
    if serif:
        names = (
            [
                "DejaVuSerif-Bold.ttf",
                "NotoSerif-Bold.ttf",
                "LiberationSerif-Bold.ttf",
                "Georgia Bold.ttf",
                "georgiab.ttf",
                "Times New Roman Bold.ttf",
            ]
            if bold
            else [
                "DejaVuSerif.ttf",
                "NotoSerif-Regular.ttf",
                "LiberationSerif-Regular.ttf",
                "Georgia.ttf",
                "georgia.ttf",
                "Times New Roman.ttf",
            ]
        )
    else:
        names = (
            [
                "DejaVuSans-Bold.ttf",
                "NotoSans-Bold.ttf",
                "LiberationSans-Bold.ttf",
                "Arial Bold.ttf",
                "arialbd.ttf",
            ]
            if bold
            else [
                "DejaVuSans.ttf",
                "NotoSans-Regular.ttf",
                "LiberationSans-Regular.ttf",
                "Arial.ttf",
                "arial.ttf",
            ]
        )

    search_roots = [
        Path("/usr/share/fonts"),
        Path("/System/Library/Fonts"),
        Path("/Library/Fonts"),
        Path("C:/Windows/Fonts"),
    ]
    found: list[Path] = []
    for root in search_roots:
        if not root.exists():
            continue
        for name in names:
            direct = root / name
            if direct.is_file():
                found.append(direct)
        if not found and root == Path("/usr/share/fonts"):
            for name in names:
                for match in root.rglob(name):
                    found.append(match)
                    break
                if found:
                    break
    return found


def resolve_font_path(
    font_name: str,
    *,
    bold: bool = False,
    fonts_dir: Path | str | None = None,
) -> Path | None:
    """Locate a TrueType/OpenType font file in fonts_dir or OS font folders."""
    directory = Path(fonts_dir) if fonts_dir is not None else _default_fonts_dir()
    normalized = re.sub(r"[^a-z0-9]+", "", (font_name or "").lower())

    if directory.is_dir():
        font_files = sorted(
            p for p in directory.iterdir()
            if p.is_file() and p.suffix.lower() in (".ttf", ".otf")
        )
        matched = [
            p for p in font_files
            if normalized and normalized in re.sub(r"[^a-z0-9]+", "", p.stem.lower())
        ]
        if matched:
            if bold:
                for p in matched:
                    if "bold" in p.stem.lower() and "italic" not in p.stem.lower():
                        return p
            for p in matched:
                if "regular" in p.stem.lower() or (
                    "bold" not in p.stem.lower() and "italic" not in p.stem.lower()
                ):
                    return p
            return matched[0]
        if font_files:
            for p in font_files:
                if "astra" in p.stem.lower():
                    if not bold or "bold" in p.stem.lower():
                        return p
            return font_files[0]

    prefer_serif = "sans" not in normalized and "inter" not in normalized
    candidates = _system_font_candidates(bold=bold, serif=prefer_serif)
    if not candidates:
        candidates = _system_font_candidates(bold=bold, serif=not prefer_serif)
    return candidates[0] if candidates else None


def apply_eink_profile(
    image: Image.Image,
    profile: str,
    *,
    simulate_preview: bool = False,
) -> Image.Image:
    """Apply E Ink optimization (and optional display simulation) via core.image_optimizer."""
    mode = _EINK_PROFILE_ALIASES.get((profile or "none").strip().lower(), (profile or "none").strip().lower())
    if mode in ("", "none") and not simulate_preview:
        return image

    try:
        from core.image_optimizer import optimize_and_preview_image_bytes

        buf = io.BytesIO()
        image.save(buf, format="PNG")
        out_bytes, _ = optimize_and_preview_image_bytes(
            buf.getvalue(),
            mime="image/png",
            profile_id=mode,
            simulate_eink=simulate_preview,
        )
        with Image.open(io.BytesIO(out_bytes)) as processed:
            return processed.convert("RGB")
    except Exception as e:
        logger.debug("Фолбэк E Ink профиля (%s) в Cover Studio: %s", mode, e)

    # Standalone Pillow fallback
    if mode in ("eink_bw", "eink_bw_16_dither"):
        gray = ImageOps.grayscale(image)
        gray = ImageEnhance.Contrast(gray).enhance(1.12)
        return gray.convert("RGB")
    if mode == "eink_kaleido3":
        return ImageEnhance.Color(image).enhance(0.55)
    if mode == "eink_gallery3":
        return ImageEnhance.Color(image).enhance(0.78)
    return image


def render_cover_image(
    meta: CoverMetadata,
    spec: CoverSpec | None = None,
    *,
    fonts_dir: Path | str | None = None,
    simulate_eink_preview: bool = False,
    ai_bg_image: Image.Image | None = None,
    ai_cache_path: Path | str | None = None,
) -> Image.Image:
    """Render a typographic book cover (with optional AI background) as a PIL Image."""
    effective_spec = spec or CoverSpec()
    pal = resolve_palette(effective_spec, meta.series)

    title_font_path = resolve_font_path(effective_spec.title_font, bold=True, fonts_dir=fonts_dir)
    meta_font_path = resolve_font_path(effective_spec.meta_font, bold=False, fonts_dir=fonts_dir)

    bg_img = ai_bg_image
    if bg_img is None and effective_spec.ai_bg_cache_key and ai_cache_path is not None:
        try:
            from core.cover_ai import load_cached_ai_background

            bg_img = load_cached_ai_background(effective_spec.ai_bg_cache_key, ai_cache_path)
        except Exception as e:
            logger.debug("Не удалось подгрузить AI-фон из кэша: %s", e)

    if bg_img is not None:
        from core.cover_ai import compose_ai_background_canvas

        scrim_mode = "poster" if effective_spec.template_id == "illustrated_poster" else "full"
        canvas, pal = compose_ai_background_canvas(
            bg_img,
            pal,
            canvas_size=(_CANVAS_W, _CANVAS_H),
            scrim_strength=effective_spec.ai_scrim_strength,
            series_tint=effective_spec.ai_series_tint,
            auto_contrast=True,
            scrim_mode=scrim_mode,
        )
    else:
        canvas = Image.new("RGB", (_CANVAS_W, _CANVAS_H), color=pal.bg)
    draw = ImageDraw.Draw(canvas)

    renderer = _TEMPLATE_RENDERERS.get(effective_spec.template_id, _render_eink_minimal)
    renderer(canvas, draw, meta, effective_spec, pal, title_font_path, meta_font_path)

    target_w, target_h = effective_spec.output_size
    if (target_w, target_h) != (_CANVAS_W, _CANVAS_H):
        result = canvas.resize((target_w, target_h), Image.Resampling.LANCZOS)
    else:
        result = canvas

    return apply_eink_profile(
        result,
        effective_spec.eink_profile,
        simulate_preview=simulate_eink_preview,
    )


def _encode_cover_image(img: Image.Image, spec: CoverSpec) -> bytes:
    """Encode a PIL Image as Baseline JPEG or PNG bytes according to spec."""
    buf = io.BytesIO()
    fmt = spec.output_format.upper()
    if fmt == "PNG":
        img.save(buf, format="PNG", optimize=True)
    else:
        img.save(
            buf,
            format="JPEG",
            quality=spec.jpeg_quality,
            optimize=True,
            progressive=False,
        )
    return buf.getvalue()


def render_cover_bytes(
    meta: CoverMetadata,
    spec: CoverSpec | None = None,
    *,
    fonts_dir: Path | str | None = None,
    simulate_eink_preview: bool = False,
    ai_bg_image: Image.Image | None = None,
    ai_cache_path: Path | str | None = None,
) -> bytes:
    """Render cover and encode as Baseline JPEG or PNG bytes for FB2 embedding."""
    effective_spec = spec or CoverSpec()
    img = render_cover_image(
        meta,
        effective_spec,
        fonts_dir=fonts_dir,
        simulate_eink_preview=simulate_eink_preview,
        ai_bg_image=ai_bg_image,
        ai_cache_path=ai_cache_path,
    )
    return _encode_cover_image(img, effective_spec)


def render_cover_preview_pair(
    meta: CoverMetadata,
    spec: CoverSpec | None = None,
    *,
    fonts_dir: Path | str | None = None,
    preview_eink_mode: str = "none",
    ai_bg_image: Image.Image | None = None,
    ai_cache_path: Path | str | None = None,
) -> tuple[bytes, bytes]:
    """Render base cover once and return ``(rendered_bytes, preview_bytes)``.

    When ``preview_eink_mode`` is set, applies the E Ink preview profile directly
    to the already-rendered base image instead of rendering the cover twice.
    """
    effective_spec = spec or CoverSpec()
    base_img = render_cover_image(
        meta,
        effective_spec,
        fonts_dir=fonts_dir,
        simulate_eink_preview=False,
        ai_bg_image=ai_bg_image,
        ai_cache_path=ai_cache_path,
    )
    rendered_bytes = _encode_cover_image(base_img, effective_spec)
    mode = (preview_eink_mode or "none").strip().lower()
    if mode not in ("", "none"):
        sim_img = apply_eink_profile(base_img, mode, simulate_preview=True)
        preview_bytes = _encode_cover_image(sim_img, effective_spec)
    else:
        preview_bytes = rendered_bytes
    return rendered_bytes, preview_bytes


def render_template_thumbnail(
    template_id: str,
    *,
    palette_id: str = "emerald",
    size: tuple[int, int] = (108, 162),
    fonts_dir: Path | str | None = None,
) -> Image.Image:
    """Render a compact preview thumbnail for template picker cards in Cover Studio UI."""
    sample = CoverMetadata(
        title="Пикник на обочине",
        author="А. и Б. Стругацкие",
        series="Мир Полудня",
        series_number="1",
        genre="Фантастика",
    )
    spec = CoverSpec(
        template_id=template_id if template_id in TEMPLATES else "eink_minimal",
        palette_id=palette_id,
        show_genre_badge=True,
        output_size=size,
    )
    return render_cover_image(sample, spec, fonts_dir=fonts_dir)
