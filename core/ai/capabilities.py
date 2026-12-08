"""Unified synchronous capability & readiness resolver for optional AI services.

Pure-Python module (zero PyQt6 imports, zero network calls) used by Settings,
Converter menus, X-Ray, Cover Studio, and Audiobook dialogs to determine whether
each AI service (LLM, Image Generation, TTS) is enabled and configured.
"""

from __future__ import annotations

import ipaddress
import urllib.parse
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from core.ai.client import (
    DEFAULT_IMAGE_URLS,
    DEFAULT_LLM_URLS,
    ENV_IMAGE_API_KEY,
    ENV_LLM_API_KEY,
    LOCAL_IMAGE_PROVIDERS,
    LOCAL_LLM_PROVIDERS,
    resolve_ai_secret,
)
from core.ai.tts import DEFAULT_TTS_URLS, OPENAI_COMPAT_TTS_ENGINES

__all__ = [
    "AiCapabilityStatus",
    "NETWORK_TTS_ENGINES",
    "get_all_ai_statuses",
    "get_image_status",
    "get_llm_status",
    "get_tts_status",
]

NETWORK_TTS_ENGINES: frozenset[str] = frozenset((*OPENAI_COMPAT_TTS_ENGINES, "ollama_tts", "silero"))


@dataclass(frozen=True)
class AiCapabilityStatus:
    """Readiness snapshot for a single AI service."""

    service: str  # "llm" | "image" | "tts"
    enabled: bool
    configured: bool
    ready: bool
    reason_code: str  # "ready" | "master_disabled" | "service_disabled" | "missing_url" | "missing_model" | "missing_api_key" | "local_disabled"
    message: str


def _is_truthy(val: Any, *, default: bool = False) -> bool:
    if val is None:
        return default
    if isinstance(val, bool):
        return val
    return str(val).strip().lower() in ("true", "1", "yes", "on")


def _is_local_url(url: str) -> bool:
    """Return True if URL targets localhost or a private/loopback IP."""
    try:
        host = (urllib.parse.urlparse(url).hostname or "").strip().lower()
    except Exception:
        return False
    if not host:
        return False
    if host in ("localhost", "127.0.0.1", "::1") or host.endswith(".local"):
        return True
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_loopback or ip.is_private or ip.is_link_local
    except ValueError:
        return False


def _check_service_switch(
    app_settings: Mapping[str, Any] | None,
    service_key: str,
) -> tuple[bool, str]:
    """Evaluate two-level AI switch: master ``ai_enabled`` + per-service key.

    If ``service_key`` is omitted from a minimal dict (e.g. legacy unit tests),
    it inherits ``ai_enabled`` for backward compatibility. When present (as in
    ``get_default_app_settings()`` and saved ``settings.json``), it is strictly
    enforced.
    """
    if not isinstance(app_settings, Mapping):
        return False, "master_disabled"
    if not _is_truthy(app_settings.get("ai_enabled"), default=False):
        return False, "master_disabled"
    if service_key in app_settings and app_settings.get(service_key) is not None:
        if not _is_truthy(app_settings.get(service_key), default=False):
            return False, "service_disabled"
    return True, "enabled"


def _allow_local(app_settings: Mapping[str, Any]) -> bool:
    return str(app_settings.get("ai_allow_local_endpoints", "true")).strip().lower() != "false"


def get_llm_status(app_settings: Mapping[str, Any] | None, *, lang: str = "ru") -> AiCapabilityStatus:
    """Return readiness status of the Language Model (LLM) service."""
    is_ru = (lang or "ru").strip().lower().startswith("ru")
    enabled, sw_reason = _check_service_switch(app_settings, "ai_llm_enabled")
    if not enabled:
        if sw_reason == "master_disabled":
            msg = (
                "Включите AI-модули в «Настройки → AI и плагины»."
                if is_ru
                else "Enable AI modules in Settings → AI & Plugins."
            )
        else:
            msg = (
                "Включите «Языковая модель (LLM)» в «Настройки → AI и плагины»."
                if is_ru
                else "Enable Language Model (LLM) in Settings → AI & Plugins."
            )
        return AiCapabilityStatus("llm", False, False, False, sw_reason, msg)

    assert isinstance(app_settings, Mapping)
    provider = str(app_settings.get("ai_llm_provider") or "ollama").strip().lower()
    base_url = str(app_settings.get("ai_llm_base_url") or "").strip() or DEFAULT_LLM_URLS.get(provider, "")
    if not base_url:
        msg = (
            "Укажите адрес сервера LLM в «Настройки → AI и плагины»."
            if is_ru
            else "Configure the LLM server URL in Settings → AI & Plugins."
        )
        return AiCapabilityStatus("llm", True, False, False, "missing_url", msg)

    if provider in LOCAL_LLM_PROVIDERS and not _allow_local(app_settings):
        msg = (
            "Разрешите «Локальные серверы AI» в «Настройки → AI и плагины»."
            if is_ru
            else "Enable 'Local AI endpoints' in Settings → AI & Plugins."
        )
        return AiCapabilityStatus("llm", True, False, False, "local_disabled", msg)

    if provider not in LOCAL_LLM_PROVIDERS:
        if not resolve_ai_secret(dict(app_settings), "ai_llm_api_key", ENV_LLM_API_KEY):
            msg = (
                f"Укажите API-ключ LLM ({provider}) в «Настройки → AI и плагины»."
                if is_ru
                else f"Set the LLM API key ({provider}) in Settings → AI & Plugins."
            )
            return AiCapabilityStatus("llm", True, False, False, "missing_api_key", msg)

    model = str(app_settings.get("ai_llm_model") or "").strip()
    if not model:
        msg = (
            "Укажите модель LLM в «Настройки → AI и плагины»."
            if is_ru
            else "Configure the LLM model in Settings → AI & Plugins."
        )
        return AiCapabilityStatus("llm", True, False, False, "missing_model", msg)

    ready_msg = f"Готов ({provider} · {model})" if is_ru else f"Ready ({provider} · {model})"
    return AiCapabilityStatus("llm", True, True, True, "ready", ready_msg)


def get_image_status(app_settings: Mapping[str, Any] | None, *, lang: str = "ru") -> AiCapabilityStatus:
    """Return readiness status of the Cover Studio AI image generation service."""
    is_ru = (lang or "ru").strip().lower().startswith("ru")
    enabled, sw_reason = _check_service_switch(app_settings, "ai_image_enabled")
    if not enabled:
        if sw_reason == "master_disabled":
            msg = (
                "Включите AI-модули в «Настройки → AI и плагины»."
                if is_ru
                else "Enable AI modules in Settings → AI & Plugins."
            )
        else:
            msg = (
                "Включите «Генерация изображений» в «Настройки → AI и плагины»."
                if is_ru
                else "Enable Image Generation in Settings → AI & Plugins."
            )
        return AiCapabilityStatus("image", False, False, False, sw_reason, msg)

    assert isinstance(app_settings, Mapping)
    provider = str(app_settings.get("ai_image_provider") or "comfyui").strip().lower()
    base_url = str(app_settings.get("ai_image_base_url") or "").strip() or DEFAULT_IMAGE_URLS.get(provider, "")
    if not base_url:
        msg = (
            "Укажите адрес сервера изображений в «Настройки → AI и плагины»."
            if is_ru
            else "Configure the image server URL in Settings → AI & Plugins."
        )
        return AiCapabilityStatus("image", True, False, False, "missing_url", msg)

    if provider in LOCAL_IMAGE_PROVIDERS and not _allow_local(app_settings):
        msg = (
            "Разрешите «Локальные серверы AI» в «Настройки → AI и плагины»."
            if is_ru
            else "Enable 'Local AI endpoints' in Settings → AI & Plugins."
        )
        return AiCapabilityStatus("image", True, False, False, "local_disabled", msg)

    if provider not in LOCAL_IMAGE_PROVIDERS:
        if not resolve_ai_secret(dict(app_settings), "ai_image_api_key", ENV_IMAGE_API_KEY):
            msg = (
                f"Укажите API-ключ генератора изображений ({provider}) в «Настройки → AI и плагины»."
                if is_ru
                else f"Set the image generator API key ({provider}) in Settings → AI & Plugins."
            )
            return AiCapabilityStatus("image", True, False, False, "missing_api_key", msg)

    ready_msg = f"Готов ({provider})" if is_ru else f"Ready ({provider})"
    return AiCapabilityStatus("image", True, True, True, "ready", ready_msg)


def get_tts_status(app_settings: Mapping[str, Any] | None, *, lang: str = "ru") -> AiCapabilityStatus:
    """Return readiness status of the Audiobook Narration (TTS -> M4B) service."""
    is_ru = (lang or "ru").strip().lower().startswith("ru")
    enabled, sw_reason = _check_service_switch(app_settings, "ai_tts_enabled")
    if not enabled:
        if sw_reason == "master_disabled":
            msg = (
                "Включите AI-модули в «Настройки → AI и плагины»."
                if is_ru
                else "Enable AI modules in Settings → AI & Plugins."
            )
        else:
            msg = (
                "Включите «Озвучка в аудиокнигу (TTS)» в «Настройки → AI и плагины»."
                if is_ru
                else "Enable Audiobook Narration (TTS) in Settings → AI & Plugins."
            )
        return AiCapabilityStatus("tts", False, False, False, sw_reason, msg)

    assert isinstance(app_settings, Mapping)
    engine = str(app_settings.get("ai_tts_engine") or "kokoro").strip().lower()

    if engine in NETWORK_TTS_ENGINES:
        base_url = str(app_settings.get("ai_tts_base_url") or "").strip() or DEFAULT_TTS_URLS.get(engine, "")
        if not base_url:
            msg = (
                "Укажите адрес сервера TTS в «Настройки → AI и плагины»."
                if is_ru
                else "Configure the TTS server URL in Settings → AI & Plugins."
            )
            return AiCapabilityStatus("tts", True, False, False, "missing_url", msg)
        if _is_local_url(base_url) and not _allow_local(app_settings):
            msg = (
                "Разрешите «Локальные серверы AI» в «Настройки → AI и плагины»."
                if is_ru
                else "Enable 'Local AI endpoints' in Settings → AI & Plugins."
            )
            return AiCapabilityStatus("tts", True, False, False, "local_disabled", msg)
    elif engine == "piper":
        model_path = str(app_settings.get("ai_tts_model") or "").strip()
        if not model_path:
            msg = (
                "Укажите файл модели Piper (.onnx) в «Настройки → AI и плагины»."
                if is_ru
                else "Configure the Piper .onnx model file in Settings → AI & Plugins."
            )
            return AiCapabilityStatus("tts", True, False, False, "missing_model", msg)

    ready_msg = f"Готов ({engine})" if is_ru else f"Ready ({engine})"
    return AiCapabilityStatus("tts", True, True, True, "ready", ready_msg)


def get_all_ai_statuses(
    app_settings: Mapping[str, Any] | None,
    *,
    lang: str = "ru",
) -> dict[str, AiCapabilityStatus]:
    """Return readiness statuses for all three AI services."""
    return {
        "llm": get_llm_status(app_settings, lang=lang),
        "image": get_image_status(app_settings, lang=lang),
        "tts": get_tts_status(app_settings, lang=lang),
    }
