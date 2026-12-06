"""Общий фундамент опционального интеллектуального слоя FBC GUI (HTTP, кэш, провайдеры AI)."""

from core.ai.cache import DEFAULT_AI_CACHE_FILENAME, AiCache
from core.ai.client import (
    DEFAULT_IMAGE_URLS,
    DEFAULT_LLM_URLS,
    ENV_IMAGE_API_KEY,
    ENV_LLM_API_KEY,
    IMAGE_PROVIDERS,
    LLM_PROVIDERS,
    LOCAL_IMAGE_PROVIDERS,
    LOCAL_LLM_PROVIDERS,
    chat_completion,
    resolve_ai_secret,
    test_image_connection,
    test_llm_connection,
)
from core.ai.http import (
    DEFAULT_AI_MAX_RESPONSE_BYTES,
    AiCancelledError,
    AiHttpError,
    ai_http_bytes,
    ai_http_json,
)

__all__ = [
    "AiCache",
    "AiCancelledError",
    "AiHttpError",
    "DEFAULT_AI_CACHE_FILENAME",
    "DEFAULT_AI_MAX_RESPONSE_BYTES",
    "DEFAULT_IMAGE_URLS",
    "DEFAULT_LLM_URLS",
    "ENV_IMAGE_API_KEY",
    "ENV_LLM_API_KEY",
    "IMAGE_PROVIDERS",
    "LLM_PROVIDERS",
    "LOCAL_IMAGE_PROVIDERS",
    "LOCAL_LLM_PROVIDERS",
    "ai_http_bytes",
    "ai_http_json",
    "chat_completion",
    "resolve_ai_secret",
    "test_image_connection",
    "test_llm_connection",
]
