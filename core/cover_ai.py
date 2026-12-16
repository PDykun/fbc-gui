"""AI background generation, prompt builder, and E Ink Contrast Guard for Cover Studio.

Pure-Python module (zero PyQt6 imports) safe for both GUI workers and Headless CLI.
Reuses ``core.ai`` HTTP/SSRF guard, LLM client, and SQLite ``AiCache``.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import re
import tempfile
import threading
import time
import urllib.parse
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps

from core.ai.cache import DEFAULT_AI_CACHE_FILENAME, AiCache
from core.ai.client import (
    DEFAULT_IMAGE_URLS,
    ENV_IMAGE_API_KEY,
    LOCAL_IMAGE_PROVIDERS,
    _extract_comfyui_checkpoint_names,
    chat_completion,
    resolve_ai_secret,
)
from core.ai.http import AiCancelledError, AiHttpError, ai_http_bytes, ai_http_json, allow_local_endpoints
from core.image_optimizer import open_raster_image_safely
from core.logger import get_logger

logger = get_logger("cover_ai")

__all__ = [
    "AI_STYLES",
    "CoverAiError",
    "build_cover_prompt",
    "compose_ai_background_canvas",
    "contrast_ratio",
    "derive_series_seed",
    "generate_cover_background",
    "load_cached_ai_background",
    "relative_luminance",
    "resolve_ai_cache_path",
]

MAX_AI_IMAGE_PIXELS = 40_000_000  # ~6324x6324 safeguard against decompression bombs
DEFAULT_COVER_AI_TTL_SEC = 30 * 24 * 3600  # 30 days TTL for generated AI cover backgrounds
LOCAL_IMAGE_MIN_TIMEOUT_SEC = 300.0  # Local ComfyUI/A1111/Forge cold-start + render floor (5 min)
CLOUD_IMAGE_MIN_TIMEOUT_SEC = 90.0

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


def _build_comfyui_workflow(
    prompt: str,
    *,
    model: str,
    seed: int,
    width: int,
    height: int,
    is_flux: bool = False,
) -> dict[str, Any]:
    default_ckpt = "flux1-schnell-fp8.safetensors" if is_flux else "v1-5-pruned-emaonly.safetensors"
    ckpt_name = (model or "").strip() or default_ckpt
    steps = 4 if (is_flux and "dev" not in ckpt_name.lower()) else 20
    cfg = 1.0 if is_flux else 6.5
    scheduler = "simple" if is_flux else "normal"
    return {
        "3": {
            "class_type": "KSampler",
            "inputs": {
                "seed": int(seed),
                "steps": steps,
                "cfg": cfg,
                "sampler_name": "euler",
                "scheduler": scheduler,
                "denoise": 1.0,
                "model": ["4", 0],
                "positive": ["6", 0],
                "negative": ["7", 0],
                "latent_image": ["5", 0],
            },
        },
        "4": {
            "class_type": "CheckpointLoaderSimple",
            "inputs": {"ckpt_name": ckpt_name},
        },
        "5": {
            "class_type": "EmptyLatentImage",
            "inputs": {"width": int(width), "height": int(height), "batch_size": 1},
        },
        "6": {
            "class_type": "CLIPTextEncode",
            "inputs": {"text": prompt, "clip": ["4", 1]},
        },
        "7": {
            "class_type": "CLIPTextEncode",
            "inputs": {"text": _NEGATIVE_PROMPT, "clip": ["4", 1]},
        },
        "8": {
            "class_type": "VAEDecode",
            "inputs": {"samples": ["3", 0], "vae": ["4", 2]},
        },
        "9": {
            "class_type": "SaveImage",
            "inputs": {"filename_prefix": "fbc_cover_bg", "images": ["8", 0]},
        },
    }


def _list_comfyui_checkpoints(
    root: str,
    *,
    allow_local: bool,
    cancel_event: threading.Event | None,
) -> list[str] | None:
    """Запрашивает список чекпоинтов ComfyUI; возвращает None, если эндпоинты недоступны."""
    got_response = False
    for path in ("/object_info/CheckpointLoaderSimple", "/models/checkpoints"):
        try:
            data = ai_http_json(
                f"{root}{path}",
                method="GET",
                timeout=15.0,
                allow_local=allow_local,
                cancel_event=cancel_event,
            )
            got_response = True
            names = _extract_comfyui_checkpoint_names(data)
            if names:
                return names
        except AiCancelledError:
            raise
        except AiHttpError:
            continue
    return [] if got_response else None


def _select_comfyui_checkpoint(
    available: list[str],
    *,
    is_flux: bool,
) -> str:
    default_ckpt = "flux1-schnell-fp8.safetensors" if is_flux else "v1-5-pruned-emaonly.safetensors"
    if default_ckpt in available:
        return default_ckpt
    if is_flux:
        for name in available:
            if "flux" in name.lower():
                return name
    return available[0]


def _format_comfyui_prompt_error(
    err: AiHttpError,
    ckpt_name: str,
    available: list[str] | None = None,
) -> str:
    """Преобразует HTTP 400 JSON с node_errors ComfyUI в понятное сообщение."""
    if err.status_code != 400 or not err.body:
        return str(err)
    try:
        payload = json.loads(err.body)
    except Exception:
        return str(err)
    if not isinstance(payload, dict):
        return str(err)

    node_errors = payload.get("node_errors")
    if isinstance(node_errors, dict) and node_errors:
        parts: list[str] = []
        for node_id, node_info in node_errors.items():
            if not isinstance(node_info, dict):
                continue
            errs = node_info.get("errors")
            if not isinstance(errs, list):
                continue
            for item in errs:
                if not isinstance(item, dict):
                    continue
                etype = str(item.get("type") or "").strip()
                msg = str(item.get("message") or "").strip()
                details = str(item.get("details") or "").strip()
                extra = item.get("extra_info") if isinstance(item.get("extra_info"), dict) else {}
                input_name = str(extra.get("input_name") or "").strip()
                if etype == "value_not_in_list" and (str(node_id) == "4" or input_name == "ckpt_name"):
                    avail_hint = ""
                    if available:
                        preview = ", ".join(available[:5])
                        if len(available) > 5:
                            preview += f" (+{len(available) - 5})"
                        avail_hint = f" Available: {preview}."
                    elif available == []:
                        avail_hint = " ComfyUI models/checkpoints folder is empty."
                    return (
                        f"ComfyUI checkpoint '{ckpt_name}' not found.{avail_hint}"
                        " Select an installed checkpoint in Settings → AI → Image Generation."
                    )
                summary = f"{msg}: {details}" if (msg and details) else (details or msg or etype)
                if summary:
                    parts.append(f"node {node_id}: {summary}")
        if parts:
            return "ComfyUI validation error — " + "; ".join(parts)

    top_err = payload.get("error")
    if isinstance(top_err, dict):
        top_msg = str(top_err.get("message") or "").strip()
        top_det = str(top_err.get("details") or "").strip()
        if top_msg and top_det:
            return f"ComfyUI error: {top_msg} ({top_det})"
        if top_msg:
            return f"ComfyUI error: {top_msg}"
    return str(err)


def _extract_comfyui_history_error(entry: Mapping[str, Any]) -> str:
    """Возвращает текст ошибки выполнения из /history/{prompt_id}, если статус равен error."""
    status = entry.get("status")
    if not isinstance(status, Mapping):
        return ""
    if str(status.get("status_str") or "").strip().lower() != "error":
        return ""
    messages = status.get("messages")
    if isinstance(messages, list):
        for msg in messages:
            if isinstance(msg, list) and len(msg) >= 2 and msg[0] == "execution_error" and isinstance(msg[1], Mapping):
                info = msg[1]
                exc_msg = str(info.get("exception_message") or "").strip()
                node_type = str(info.get("node_type") or "").strip()
                if node_type and exc_msg:
                    return f"{node_type}: {exc_msg}"
                if exc_msg:
                    return exc_msg
    return "Execution failed in ComfyUI"


def _extract_comfyui_history_image(entry: Mapping[str, Any]) -> dict[str, Any] | None:
    outputs = entry.get("outputs")
    if not isinstance(outputs, Mapping):
        return None
    for node_out in outputs.values():
        imgs = node_out.get("images") if isinstance(node_out, Mapping) else None
        if isinstance(imgs, list) and imgs and isinstance(imgs[0], dict):
            return imgs[0]
    return None


def _generate_comfyui(
    base_url: str,
    prompt: str,
    *,
    model: str,
    is_flux: bool = False,
    seed: int,
    width: int,
    height: int,
    timeout: float,
    allow_local: bool,
    cancel_event: threading.Event | None,
) -> bytes:
    root = base_url.rstrip("/")
    eff_model = (model or "").strip()
    available_checkpoints: list[str] | None = None
    if not eff_model:
        available_checkpoints = _list_comfyui_checkpoints(
            root, allow_local=allow_local, cancel_event=cancel_event
        )
        if available_checkpoints == []:
            raise CoverAiError(
                "ComfyUI has no checkpoints installed in models/checkpoints. "
                "Add a .safetensors checkpoint and restart ComfyUI."
            )
        if available_checkpoints:
            eff_model = _select_comfyui_checkpoint(available_checkpoints, is_flux=is_flux)

    workflow = _build_comfyui_workflow(
        prompt, model=eff_model, seed=seed, width=width, height=height, is_flux=is_flux
    )
    used_ckpt = str(workflow["4"]["inputs"]["ckpt_name"])
    try:
        submit = ai_http_json(
            f"{root}/prompt",
            method="POST",
            payload={"prompt": workflow},
            timeout=min(30.0, timeout),
            allow_local=allow_local,
            cancel_event=cancel_event,
        )
    except AiHttpError as e:
        if e.status_code == 400:
            if available_checkpoints is None and "value_not_in_list" in (e.body or ""):
                available_checkpoints = _list_comfyui_checkpoints(
                    root, allow_local=allow_local, cancel_event=cancel_event
                )
            raise CoverAiError(
                _format_comfyui_prompt_error(e, used_ckpt, available_checkpoints)
            ) from e
        raise

    prompt_id = str(submit.get("prompt_id") or "").strip() if isinstance(submit, dict) else ""
    if not prompt_id:
        raise CoverAiError("ComfyUI did not return prompt_id")

    wait_sec = max(15.0, float(timeout))
    deadline = time.monotonic() + wait_sec
    image_meta: dict[str, Any] | None = None
    history_url = f"{root}/history/{urllib.parse.quote(prompt_id, safe='')}"
    while True:
        if cancel_event is not None and cancel_event.is_set():
            raise AiCancelledError("Generation cancelled")
        history = ai_http_json(
            history_url,
            method="GET",
            timeout=15.0,
            allow_local=allow_local,
            cancel_event=cancel_event,
        )
        entry = history.get(prompt_id) if isinstance(history, dict) else None
        if isinstance(entry, dict):
            exec_err = _extract_comfyui_history_error(entry)
            if exec_err:
                raise CoverAiError(f"ComfyUI execution error: {exec_err}")
            image_meta = _extract_comfyui_history_image(entry)
            if image_meta is not None:
                break
        if time.monotonic() >= deadline:
            break
        if cancel_event is not None:
            if cancel_event.wait(0.5):
                raise AiCancelledError("Generation cancelled")
        else:
            time.sleep(0.5)

    if image_meta is None:
        raise CoverAiError(f"ComfyUI timed out waiting for rendered image after {int(round(wait_sec))}s")

    qs = urllib.parse.urlencode(
        {
            "filename": str(image_meta.get("filename") or ""),
            "subfolder": str(image_meta.get("subfolder") or ""),
            "type": str(image_meta.get("type") or "output"),
        }
    )
    _status, _headers, raw = ai_http_bytes(
        f"{root}/view?{qs}",
        method="GET",
        timeout=30.0,
        allow_local=allow_local,
        cancel_event=cancel_event,
    )
    return raw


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
    min_timeout = LOCAL_IMAGE_MIN_TIMEOUT_SEC if provider in LOCAL_IMAGE_PROVIDERS else CLOUD_IMAGE_MIN_TIMEOUT_SEC
    try:
        configured_timeout = float(app_settings.get("ai_llm_timeout_sec", min_timeout) or min_timeout)
    except (TypeError, ValueError):
        configured_timeout = min_timeout
    timeout = max(min_timeout, configured_timeout)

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
                timeout=timeout,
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
                allow_local=allow_local,
                cancel_event=cancel_event,
            )
        elif provider == "openai_images":
            api_key = resolve_ai_secret(app_settings, "ai_image_api_key", ENV_IMAGE_API_KEY)
            raw_bytes = _generate_openai_images(
                base_url,
                clean_prompt,
                model=model,
                api_key=api_key,
                timeout=timeout,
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


# ── WCAG Luminance & E Ink Contrast Guard ────────────────────────────────────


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
