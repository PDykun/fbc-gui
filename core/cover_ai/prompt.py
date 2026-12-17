"""Prompt builder, art styles, deterministic series seed, and cache path helpers for Cover Studio AI."""

from __future__ import annotations

import hashlib
import re
import tempfile
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from core.ai.cache import DEFAULT_AI_CACHE_FILENAME
from core.ai.client import chat_completion
from core.ai.http import AiCancelledError
from core.logger import get_logger

logger = get_logger("cover_ai")

AI_STYLES: dict[str, dict[str, str]] = {
    "auto": {
        "name_ru": "Авто (по жанру)",
        "name_en": "Auto (by genre)",
        "prompt": "",
    },
    "oil_painting": {
        "name_ru": "Живопись",
        "name_en": "Oil Painting",
        "prompt": "classic painterly book cover oil illustration, rich atmospheric lighting, fine brushstrokes",
    },
    "engraving": {
        "name_ru": "Гравюра (E Ink)",
        "name_en": "Engraving (E Ink)",
        "prompt": "fine woodcut engraving and ink etching illustration, dramatic chiaroscuro, crisp linework, vintage print",
    },
    "scifi_art": {
        "name_ru": "Sci-Fi арт",
        "name_en": "Sci-Fi Art",
        "prompt": "cinematic science fiction concept art, vast atmospheric scale, volumetric light, matte painting",
    },
    "watercolor": {
        "name_ru": "Акварель",
        "name_en": "Watercolor",
        "prompt": "delicate atmospheric watercolor and gouache illustration, soft layered washes, textured paper grain",
    },
    "minimal_abstract": {
        "name_ru": "Минимализм",
        "name_en": "Minimalist",
        "prompt": "minimalist editorial graphic art, subtle geometric shapes, refined tonal composition, calm mood",
    },
}

_GENRE_STYLE_HINTS: tuple[tuple[tuple[str, ...], str], ...] = (
    (
        ("фэнтез", "fantasy", "маги", "сказк", "миф", "эпос", "дракон", "ведьм"),
        "epic atmospheric fantasy book cover painting, ancient misty landscape, dramatic twilight sky, painterly brushwork",
    ),
    (
        ("фантаст", "sci-fi", "scifi", "космос", "кибер", "постапок", "антиутоп", "space", "cyber"),
        "cinematic science fiction matte painting, distant horizon, cosmic glow, atmospheric depth, moody lighting",
    ),
    (
        ("детектив", "триллер", "кримин", "нуар", "detective", "thriller", "mystery", "noir"),
        "moody noir atmospheric illustration, rain-slicked street shadows, foggy lamplight, dramatic contrast",
    ),
    (
        ("ужас", "мистик", "готик", "horror", "gothic"),
        "dark gothic atmospheric painting, mist-shrouded silhouettes, eerie moonlight, subtle chiaroscuro",
    ),
    (
        ("истор", "приключ", "воен", "вестерн", "history", "historical", "adventure"),
        "classical historical oil painting illustration, golden hour light, sweeping scenic vista, timeless mood",
    ),
    (
        ("роман", "любов", "драм", "проза", "классик", "romance", "drama", "prose", "classic"),
        "refined literary book cover painting, soft natural light, evocative serene landscape, subtle textures",
    ),
    (
        ("наук", "нон-фикш", "бизнес", "психолог", "философ", "техн", "nonfiction", "science", "business"),
        "modern minimalist editorial illustration, abstract architectural forms, balanced negative space, clean palette",
    ),
    (
        ("поэз", "стих", "poetry"),
        "delicate lyrical watercolor illustration, soft botanical silhouettes, dreamy diffused light, textured paper",
    ),
)

_NEGATIVE_PROMPT = (
    "text, letters, typography, title, words, watermark, signature, logo, "
    "frame, border, barcode, blurry, low quality, deformed"
)

_SYSTEM_PROMPT_COVER = (
    "You are an expert book cover art director. Convert the provided book metadata and "
    "annotation into a single concise English visual prompt (35-75 words) for an AI image generator. "
    "Describe only the visual scene, atmosphere, lighting, color mood, and artistic medium. "
    "Leave calm negative space for title typography. "
    "STRICTLY forbid any text, letters, words, logos, watermarks, or book mockups. "
    "Reply with ONLY the prompt text, no quotes, no markdown, no explanations."
)


class CoverAiError(RuntimeError):
    """Raised when AI cover background generation fails."""


def derive_series_seed(series: str = "", title: str = "") -> int:
    """Derive a deterministic 31-bit positive seed from series name (or title)."""
    key = re.sub(r"\s+", " ", (series or title or "fbc_cover").strip().lower())
    digest = hashlib.sha256(key.encode("utf-8")).digest()
    return (int.from_bytes(digest[:4], "big") & 0x7FFFFFFF) or 42


def resolve_ai_cache_path(base_dir: str | Path | None = None) -> Path:
    """Return path to ``ai_cache.sqlite`` inside ``base_dir`` or a temp fallback."""
    if base_dir:
        return Path(base_dir) / DEFAULT_AI_CACHE_FILENAME
    return Path(tempfile.gettempdir()) / "fbc_gui_ai_cache" / DEFAULT_AI_CACHE_FILENAME


def _is_llm_usable(app_settings: Mapping[str, Any] | None) -> bool:
    from core.ai.capabilities import get_llm_status

    return get_llm_status(app_settings).ready


def _genre_style_phrase(genre: str) -> str:
    low = (genre or "").strip().lower()
    if low:
        for needles, phrase in _GENRE_STYLE_HINTS:
            if any(n in low for n in needles):
                return phrase
    return "atmospheric editorial book cover illustration, painterly textures, balanced lighting, calm mood"


def _extract_annotation_snippet(annotation: str, max_chars: int = 240) -> str:
    cleaned = re.sub(r"<[^>]+>", " ", annotation or "")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if len(cleaned) <= max_chars:
        return cleaned
    cut = cleaned[:max_chars].rsplit(" ", 1)[0].strip(" ,;:-")
    return cut or cleaned[:max_chars]


def _deterministic_cover_prompt(meta: Any, style: str = "auto") -> str:
    title = str(getattr(meta, "title", "") or "").strip()
    genre = str(getattr(meta, "genre", "") or "").strip()
    series = str(getattr(meta, "series", "") or "").strip()
    annotation = _extract_annotation_snippet(str(getattr(meta, "annotation", "") or ""), max_chars=220)

    style_info = AI_STYLES.get((style or "auto").strip().lower(), AI_STYLES["auto"])
    style_phrase = style_info["prompt"] or _genre_style_phrase(genre)

    parts = [style_phrase]
    if genre:
        parts.append(f"inspired by {genre} mood")
    if series:
        parts.append(f"cohesive visual theme for series '{series}'")
    elif title and title != "Без названия":
        parts.append(f"evoking the theme of '{title}'")
    if annotation:
        parts.append(f"scene atmosphere: {annotation}")
    parts.append(
        "vertical 2:3 book cover background artwork, generous calm negative space for typography, "
        "no text, no letters, no watermark, no border"
    )
    return ", ".join(p for p in parts if p)


def build_cover_prompt(
    meta: Any,
    *,
    app_settings: Mapping[str, Any] | None = None,
    style: str = "auto",
    use_llm: bool = True,
    cancel_event: threading.Event | None = None,
) -> str:
    """Build an English art prompt from book metadata and annotation.

    Uses the configured LLM via ``core.ai.client.chat_completion`` when ``use_llm=True``
    and LLM settings are ready; falls back cleanly to a deterministic genre/style prompt.
    """
    fallback = _deterministic_cover_prompt(meta, style=style)
    if not use_llm or not _is_llm_usable(app_settings):
        return fallback

    style_key = (style or "auto").strip().lower()
    style_hint = AI_STYLES.get(style_key, AI_STYLES["auto"]).get("prompt", "")
    title = str(getattr(meta, "title", "") or "").strip()
    author = str(getattr(meta, "author", "") or "").strip()
    series = str(getattr(meta, "series", "") or "").strip()
    genre = str(getattr(meta, "genre", "") or "").strip()
    annotation = _extract_annotation_snippet(str(getattr(meta, "annotation", "") or ""), max_chars=900)

    user_lines = []
    if title:
        user_lines.append(f"Title: {title}")
    if author:
        user_lines.append(f"Author: {author}")
    if series:
        user_lines.append(f"Series: {series}")
    if genre:
        user_lines.append(f"Genre: {genre}")
    if style_hint:
        user_lines.append(f"Requested art style: {style_hint}")
    if annotation:
        user_lines.append(f"Annotation: {annotation}")

    if not user_lines:
        return fallback

    try:
        resp = chat_completion(
            app_settings or {},
            [
                {"role": "system", "content": _SYSTEM_PROMPT_COVER},
                {"role": "user", "content": "\n".join(user_lines)},
            ],
            temperature=0.45,
            max_tokens=180,
            cancel_event=cancel_event,
        )
        cleaned = re.sub(r"\s+", " ", (resp or "").strip()).strip("\"'` ")
        if cleaned and len(cleaned) >= 12:
            low = cleaned.lower()
            if "no text" not in low:
                cleaned = f"{cleaned}, no text, no letters, no watermark"
            return cleaned
    except AiCancelledError:
        raise
    except Exception as e:
        logger.debug("LLM-генерация промпта обложки не удалась, используется фолбэк: %s", e)

    return fallback
