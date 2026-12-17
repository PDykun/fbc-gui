"""AI background generation, prompt builder, and E Ink Contrast Guard for Cover Studio.

Pure-Python package (zero PyQt6 imports) safe for both GUI workers and Headless CLI.
Reuses ``core.ai`` HTTP/SSRF guard, LLM client, and SQLite ``AiCache``.
"""

from __future__ import annotations

from core.cover_ai.backends import (
    DEFAULT_COVER_AI_TTL_SEC as DEFAULT_COVER_AI_TTL_SEC,
)
from core.cover_ai.backends import (
    DEFAULT_IMAGE_TIMEOUT_SEC,
    generate_cover_background,
    load_cached_ai_background,
    resolve_image_timeout_sec,
)
from core.cover_ai.backends import (
    MAX_AI_IMAGE_PIXELS as MAX_AI_IMAGE_PIXELS,
)
from core.cover_ai.backends import (
    UNLIMITED_HTTP_IMAGE_TIMEOUT_SEC as UNLIMITED_HTTP_IMAGE_TIMEOUT_SEC,
)
from core.cover_ai.backends import (
    _validate_and_normalize_png as _validate_and_normalize_png,
)
from core.cover_ai.canvas import (
    _worst_zone_contrast as _worst_zone_contrast,
)
from core.cover_ai.canvas import (
    compose_ai_background_canvas,
    contrast_ratio,
    relative_luminance,
)
from core.cover_ai.comfyui import (
    COMFYUI_IDLE_TIMEOUT_SEC,
)
from core.cover_ai.comfyui import (
    _ComfyUiWsClient as _ComfyUiWsClient,
)
from core.cover_ai.comfyui import (
    _generate_comfyui as _generate_comfyui,
)
from core.cover_ai.comfyui import (
    _interrupt_comfyui as _interrupt_comfyui,
)
from core.cover_ai.prompt import (
    AI_STYLES,
    CoverAiError,
    build_cover_prompt,
    derive_series_seed,
    resolve_ai_cache_path,
)

__all__ = [
    "AI_STYLES",
    "COMFYUI_IDLE_TIMEOUT_SEC",
    "CoverAiError",
    "DEFAULT_IMAGE_TIMEOUT_SEC",
    "build_cover_prompt",
    "compose_ai_background_canvas",
    "contrast_ratio",
    "derive_series_seed",
    "generate_cover_background",
    "load_cached_ai_background",
    "relative_luminance",
    "resolve_ai_cache_path",
    "resolve_image_timeout_sec",
]
