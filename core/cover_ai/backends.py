"""Image generation backends (A1111/Forge, OpenAI Images), caching, and PNG validation."""

from __future__ import annotations

import base64
import io
import re
import threading
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from PIL import Image

from core.ai.cache import AiCache
from core.ai.client import (
    DEFAULT_IMAGE_URLS,
    ENV_IMAGE_API_KEY,
    LOCAL_IMAGE_PROVIDERS,
    resolve_ai_secret,
)
from core.ai.http import AiCancelledError, AiHttpError, ai_http_bytes, ai_http_json, allow_local_endpoints
from core.cover_ai.comfyui import _generate_comfyui
from core.cover_ai.prompt import _NEGATIVE_PROMPT, CoverAiError, derive_series_seed
from core.image_optimizer import open_raster_image_safely
from core.logger import get_logger

logger = get_logger("cover_ai")

MAX_AI_IMAGE_PIXELS = 40_000_000  # ~6324x6324 safeguard against decompression bombs
DEFAULT_COVER_AI_TTL_SEC = 30 * 24 * 3600  # 30 days TTL for generated AI cover backgrounds
DEFAULT_IMAGE_TIMEOUT_SEC = 600.0  # Default total render timeout (10 min)
UNLIMITED_HTTP_IMAGE_TIMEOUT_SEC = 3600.0  # Upper socket timeout for HTTP-only providers when timeout=0


def resolve_image_timeout_sec(app_settings: Mapping[str, Any] | None) -> tuple[float, bool]:
    """Возвращает ``(timeout_sec, unlimited)`` для генерации AI-изображений.

    - По умолчанию: ``(600.0, False)`` (фиксированный лимит 600 с на весь рендер).
    - При ``ai_image_timeout_sec == 0`` (или <= 0): ``(0.0, True)`` — без общего лимита;
      для ComfyUI включается таймаут простоя, продлеваемый при каждом новом шаге прогресса.
    """
    raw = app_settings.get("ai_image_timeout_sec") if isinstance(app_settings, Mapping) else None
    if raw is None or str(raw).strip() == "":
        return DEFAULT_IMAGE_TIMEOUT_SEC, False
    try:
        val = float(str(raw).strip())
    except (TypeError, ValueError):
        return DEFAULT_IMAGE_TIMEOUT_SEC, False
    if val <= 0:
        return 0.0, True
    return max(15.0, val), False


def _validate_and_normalize_png(raw_bytes: bytes) -> bytes:
    """Validate decoded image bytes with Pillow pixel cap and normalize to RGB PNG."""
    if not raw_bytes:
        raise CoverAiError("Image provider returned empty response")
    img = None
    try:
        img = open_raster_image_safely(raw_bytes, max_pixels=MAX_AI_IMAGE_PIXELS, load=True)
        if img is None:
            raise CoverAiError("Image provider returned empty response")
        w, h = img.size
        if w < 64 or h < 64:
            raise CoverAiError(f"Generated image is too small: {w}x{h}")
        if w * h > MAX_AI_IMAGE_PIXELS:
            raise CoverAiError(f"Generated image exceeds pixel limit: {w}x{h}")
        rgb = img.convert("RGB")
        out = io.BytesIO()
        rgb.save(out, format="PNG", optimize=True)
        return out.getvalue()
    except CoverAiError:
        raise
    except Exception as e:
        raise CoverAiError(f"Invalid image data from provider: {e}") from e
    finally:
        if img is not None:
            try:
                img.close()
            except Exception:
                pass


def _generate_a1111(
    base_url: str,
    prompt: str,
    *,
    model: str = "",
    is_forge: bool = False,
    seed: int,
    width: int,
    height: int,
    timeout: float,
    allow_local: bool,
    cancel_event: threading.Event | None,
) -> bytes:
    url = f"{base_url.rstrip('/')}/sdapi/v1/txt2img"
    is_flux_model = is_forge and ("flux" in (model or "").lower())
    payload: dict[str, Any] = {
        "prompt": prompt,
        "negative_prompt": "" if is_flux_model else _NEGATIVE_PROMPT,
        "width": int(width),
        "height": int(height),
        "steps": 4 if (is_flux_model and "schnell" in (model or "").lower()) else 20,
        "cfg_scale": 1.0 if is_flux_model else 6.5,
        "seed": int(seed),
        "batch_size": 1,
    }
    if is_flux_model:
        payload["distilled_cfg_scale"] = 3.5
    if model:
        payload["override_settings"] = {"sd_model_checkpoint": model}
    resp = ai_http_json(
        url,
        method="POST",
        payload=payload,
        timeout=timeout,
        allow_local=allow_local,
        cancel_event=cancel_event,
    )
    images = resp.get("images") if isinstance(resp, dict) else None
    if not isinstance(images, list) or not images or not isinstance(images[0], str):
        raise CoverAiError("SD WebUI response contains no images")
    raw_b64 = images[0].split(",", 1)[-1]
    try:
        return base64.b64decode(raw_b64)
    except Exception as e:
        raise CoverAiError(f"Failed to decode SD WebUI base64 image: {e}") from e


def _generate_openai_images(
    base_url: str,
    prompt: str,
    *,
    model: str,
    api_key: str,
    timeout: float,
    allow_local: bool,
    cancel_event: threading.Event | None,
) -> bytes:
    if not api_key:
        raise CoverAiError(f"API key required for OpenAI Images (set {ENV_IMAGE_API_KEY} or key in Settings)")
    eff_model = (model or "").strip() or "gpt-image-1"
    url = f"{base_url.rstrip('/')}/images/generations"
    size = "1024x1536" if "gpt-image" in eff_model.lower() else "1024x1792"
    if "dall-e-2" in eff_model.lower():
        size = "1024x1024"
    payload: dict[str, Any] = {
        "model": eff_model,
        "prompt": prompt,
        "n": 1,
        "size": size,
    }
    if "dall-e" in eff_model.lower():
        payload["response_format"] = "b64_json"
    headers = {"Authorization": f"Bearer {api_key}"}
    resp = ai_http_json(
        url,
        method="POST",
        payload=payload,
        headers=headers,
        timeout=timeout,
        allow_local=allow_local,
        cancel_event=cancel_event,
    )
    data_list = resp.get("data") if isinstance(resp, dict) else None
    if not isinstance(data_list, list) or not data_list or not isinstance(data_list[0], dict):
        raise CoverAiError("OpenAI Images response contains no data")
    item = data_list[0]
    b64_val = item.get("b64_json")
    if isinstance(b64_val, str) and b64_val:
        try:
            return base64.b64decode(b64_val)
        except Exception as e:
            raise CoverAiError(f"Failed to decode base64 image: {e}") from e
    img_url = item.get("url")
    if isinstance(img_url, str) and img_url:
        _status, _headers, raw = ai_http_bytes(
            img_url,
            method="GET",
            timeout=30.0,
            allow_local=False,
            cancel_event=cancel_event,
        )
        return raw
    raise CoverAiError("OpenAI Images response contains neither b64_json nor url")


def generate_cover_background(
    prompt: str,
    app_settings: Mapping[str, Any],
    *,
    seed: int | None = None,
    width: int = 768,
    height: int = 1152,
    style: str = "auto",
    cache_path: str | Path | None = None,
    use_cache: bool = True,
    cancel_event: threading.Event | None = None,
    on_progress: Callable[[str, int, int], None] | None = None,
) -> tuple[bytes, str]:
    """Generate a background illustration via configured AI image provider and cache it.

    Returns ``(png_bytes, cache_key)``.
    """
    from core.ai.capabilities import get_image_status

    clean_prompt = re.sub(r"\s+", " ", (prompt or "").strip())
    if not clean_prompt:
        raise CoverAiError("Prompt cannot be empty")
    img_status = get_image_status(app_settings, lang="en")
    if not img_status.ready:
        raise CoverAiError(img_status.message)

    provider = str(app_settings.get("ai_image_provider", "comfyui") or "comfyui").strip().lower()
    base_url = str(app_settings.get("ai_image_base_url", "") or "").strip() or DEFAULT_IMAGE_URLS.get(provider, "")
    if not base_url:
        raise CoverAiError(f"Unsupported image provider or empty URL: {provider}")

    allow_local = allow_local_endpoints(app_settings) and provider in LOCAL_IMAGE_PROVIDERS

    model = str(app_settings.get("ai_image_model", "") or "").strip()
    timeout, unlimited = resolve_image_timeout_sec(app_settings)
    http_timeout = UNLIMITED_HTTP_IMAGE_TIMEOUT_SEC if unlimited else timeout

    eff_seed = int(seed) if seed is not None else derive_series_seed("", clean_prompt)
    cache_key = AiCache.make_key(
        "cover_bg",
        provider,
        model,
        clean_prompt,
        style,
        eff_seed,
        int(width),
        int(height),
    )

    if use_cache and cache_path is not None:
        try:
            with AiCache(cache_path) as cache:
                cached = cache.get(cache_key)
                if cached and cached.get("payload"):
                    return bytes(cached["payload"]), cache_key
        except Exception as e:
            logger.debug("Ошибка чтения AI-кэша обложек: %s", e)

    try:
        if provider in ("a1111", "forge"):
            raw_bytes = _generate_a1111(
                base_url,
                clean_prompt,
                model=model,
                is_forge=(provider == "forge"),
                seed=eff_seed,
                width=width,
                height=height,
                timeout=http_timeout,
                allow_local=allow_local,
                cancel_event=cancel_event,
            )
        elif provider in ("comfyui", "comfyui_flux"):
            raw_bytes = _generate_comfyui(
                base_url,
                clean_prompt,
                model=model,
                is_flux=(provider == "comfyui_flux"),
                seed=eff_seed,
                width=width,
                height=height,
                timeout=timeout,
                unlimited=unlimited,
                allow_local=allow_local,
                cancel_event=cancel_event,
                on_progress=on_progress,
            )
        elif provider == "openai_images":
            api_key = resolve_ai_secret(app_settings, "ai_image_api_key", ENV_IMAGE_API_KEY)
            raw_bytes = _generate_openai_images(
                base_url,
                clean_prompt,
                model=model,
                api_key=api_key,
                timeout=http_timeout,
                allow_local=False,
                cancel_event=cancel_event,
            )
        else:
            raise CoverAiError(f"Unsupported image provider: {provider}")
    except (CoverAiError, AiCancelledError):
        raise
    except AiHttpError as e:
        raise CoverAiError(str(e)) from e

    png_bytes = _validate_and_normalize_png(raw_bytes)

    if cache_path is not None:
        try:
            with AiCache(cache_path) as cache:
                cache.set(
                    cache_key,
                    "cover_bg",
                    png_bytes,
                    content_type="image/png",
                    meta={"provider": provider, "model": model, "seed": eff_seed, "prompt": clean_prompt[:300]},
                    ttl_sec=DEFAULT_COVER_AI_TTL_SEC,
                )
        except Exception as e:
            logger.debug("Ошибка записи AI-кэша обложек: %s", e)

    return png_bytes, cache_key


def load_cached_ai_background(
    cache_key: str,
    cache_path: str | Path | None,
) -> Image.Image | None:
    """Load a cached AI background illustration as a RGB ``PIL.Image`` or return ``None``."""
    key = (cache_key or "").strip()
    if not key or cache_path is None:
        return None
    p = Path(cache_path)
    if not p.is_file():
        return None
    try:
        with AiCache(p) as cache:
            entry = cache.get(key)
        if not entry or not entry.get("payload"):
            return None
        with Image.open(io.BytesIO(entry["payload"])) as img:
            return img.convert("RGB")
    except Exception as e:
        logger.debug("Не удалось загрузить кэшированный AI-фон %s: %s", key, e)
        return None
