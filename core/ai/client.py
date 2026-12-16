"""Единый клиент для локальных и облачных LLM и генераторов изображений."""

from __future__ import annotations

import urllib.parse
from collections.abc import Callable, Mapping
from typing import Any

from core.ai.http import AiHttpError, ai_http_json, ai_http_ndjson_stream, allow_local_endpoints
from core.logger import get_logger

logger = get_logger("ai_client")

LLM_PROVIDERS = ("ollama", "openai_compat", "openai", "openrouter", "gemini")
IMAGE_PROVIDERS = ("comfyui", "comfyui_flux", "a1111", "forge", "openai_images")

LOCAL_LLM_PROVIDERS = frozenset({"ollama", "openai_compat"})
LOCAL_IMAGE_PROVIDERS = frozenset({"comfyui", "comfyui_flux", "a1111", "forge"})

DEFAULT_LLM_URLS = {
    "ollama": "http://localhost:11434",
    "openai_compat": "http://localhost:1234/v1",
    "openai": "https://api.openai.com/v1",
    "openrouter": "https://openrouter.ai/api/v1",
    "gemini": "https://generativelanguage.googleapis.com/v1beta",
}

DEFAULT_IMAGE_URLS = {
    "comfyui": "http://localhost:8188",
    "comfyui_flux": "http://localhost:8188",
    "a1111": "http://localhost:7860",
    "forge": "http://localhost:7860",
    "openai_images": "https://api.openai.com/v1",
}

ENV_LLM_API_KEY = "FBC_LLM_API_KEY"
ENV_IMAGE_API_KEY = "FBC_IMAGE_API_KEY"

OLLAMA_RECOMMENDED_LLM_MODELS = (
    "qwen2.5:7b",
    "qwen2.5:3b",
    "qwen3:8b",
    "gemma3:12b",
    "llama3.1:8b",
)

OLLAMA_RECOMMENDED_TTS_MODELS = (
    "phonon",
    "phonon:40m",
    "lfm3-audio",
)


def resolve_ai_secret(app_settings: dict[str, Any] | None, field_name: str, env_var: str) -> str:
    """Возвращает API-ключ из настроек (keyring) или переменной окружения (через core.config)."""
    from core.config import get_ai_secret_value

    return get_ai_secret_value(app_settings, field_name, env_var)


def _allow_local_for_provider(provider: str, local_providers: frozenset[str], app_settings: dict[str, Any]) -> bool:
    return allow_local_endpoints(app_settings) and (provider in local_providers)


def _get_timeout(app_settings: dict[str, Any], default: float = 60.0) -> float:
    try:
        val = float(app_settings.get("ai_llm_timeout_sec", default))
        return max(5.0, min(600.0, val))
    except (TypeError, ValueError):
        return default


def _normalize_base_url(raw_url: str, fallback: str) -> str:
    url = str(raw_url or "").strip().rstrip("/")
    return url or fallback.rstrip("/")


def test_llm_connection(app_settings: dict[str, Any], *, cancel_event=None) -> tuple[bool, str]:
    """Проверяет доступность настроенного LLM-провайдера и возвращает (ok, details)."""
    cfg = app_settings or {}
    provider = str(cfg.get("ai_llm_provider") or "ollama").strip().lower()
    if provider not in LLM_PROVIDERS:
        return False, f"Unsupported LLM provider: {provider}"

    base_url = _normalize_base_url(cfg.get("ai_llm_base_url", ""), DEFAULT_LLM_URLS[provider])
    if not base_url:
        return False, f"Missing base URL for {provider}"
    allow_local = _allow_local_for_provider(provider, LOCAL_LLM_PROVIDERS, cfg)
    api_key = resolve_ai_secret(cfg, "ai_llm_api_key", ENV_LLM_API_KEY)
    timeout = min(15.0, _get_timeout(cfg, 15.0))

    try:
        if provider == "ollama":
            data = ai_http_json(
                f"{base_url}/api/tags",
                timeout=timeout,
                allow_local=allow_local,
                cancel_event=cancel_event,
            )
            models = data.get("models") if isinstance(data, dict) else []
            names = [str(m.get("name") or "") for m in (models or []) if isinstance(m, dict) and m.get("name")]
            preview = ", ".join(names[:4]) if names else "no models installed"
            return True, f"Ollama OK ({len(names)} model(s): {preview})"

        if provider == "gemini":
            if not api_key:
                return False, "Missing Gemini API key"
            data = ai_http_json(
                f"{base_url}/models",
                headers={"x-goog-api-key": api_key},
                timeout=timeout,
                allow_local=False,
                cancel_event=cancel_event,
            )
            models = data.get("models") if isinstance(data, dict) else []
            return True, f"Gemini API OK ({len(models or [])} model(s))"

        headers: dict[str, str] = {}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        elif provider in ("openai", "openrouter"):
            return False, f"Missing API key for {provider}"

        data = ai_http_json(
            f"{base_url}/models",
            headers=headers,
            timeout=timeout,
            allow_local=allow_local,
            cancel_event=cancel_event,
        )
        models = data.get("data") if isinstance(data, dict) else []
        count = len(models) if isinstance(models, list) else 0
        return True, f"{provider} OK ({count} model(s))"
    except AiHttpError as e:
        return False, str(e)
    except Exception as e:
        return False, str(e)


def test_image_connection(app_settings: dict[str, Any], *, cancel_event=None) -> tuple[bool, str]:
    """Проверяет доступность настроенного генератора изображений и возвращает (ok, details)."""
    cfg = app_settings or {}
    provider = str(cfg.get("ai_image_provider") or "comfyui").strip().lower()
    if provider not in IMAGE_PROVIDERS:
        return False, f"Unsupported image provider: {provider}"

    base_url = _normalize_base_url(cfg.get("ai_image_base_url", ""), DEFAULT_IMAGE_URLS[provider])
    if not base_url:
        return False, f"Missing base URL for {provider}"
    allow_local = _allow_local_for_provider(provider, LOCAL_IMAGE_PROVIDERS, cfg)
    api_key = resolve_ai_secret(cfg, "ai_image_api_key", ENV_IMAGE_API_KEY)
    timeout = min(15.0, _get_timeout(cfg, 15.0))

    try:
        if provider in ("comfyui", "comfyui_flux"):
            data = ai_http_json(
                f"{base_url}/system_stats",
                timeout=timeout,
                allow_local=allow_local,
                cancel_event=cancel_event,
            )
            ver = ""
            if isinstance(data, dict):
                sys_info = data.get("system") or {}
                if isinstance(sys_info, dict):
                    ver = str(sys_info.get("comfyui_version") or "").strip()
            label = "Flux (ComfyUI)" if provider == "comfyui_flux" else "ComfyUI"
            return True, f"{label} OK{f' (v{ver})' if ver else ''}"

        if provider in ("a1111", "forge"):
            data = ai_http_json(
                f"{base_url}/sdapi/v1/sd-models",
                timeout=timeout,
                allow_local=allow_local,
                cancel_event=cancel_event,
            )
            count = len(data) if isinstance(data, list) else 0
            label = "SD WebUI Forge" if provider == "forge" else "Automatic1111"
            return True, f"{label} OK ({count} checkpoint(s))"

        if not api_key:
            return False, "Missing API key for OpenAI Images"
        data = ai_http_json(
            f"{base_url}/models",
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=timeout,
            allow_local=False,
            cancel_event=cancel_event,
        )
        models = data.get("data") if isinstance(data, dict) else []
        count = len(models) if isinstance(models, list) else 0
        return True, f"OpenAI Images API OK ({count} model(s))"
    except AiHttpError as e:
        return False, str(e)
    except Exception as e:
        return False, str(e)


def _extract_comfyui_checkpoint_names(data: Any) -> list[str]:
    """Извлекает список чекпоинтов из ответа /object_info/CheckpointLoaderSimple или /models/checkpoints."""
    raw_list: list[Any] = []
    if isinstance(data, list):
        raw_list = data
    elif isinstance(data, dict):
        node = data.get("CheckpointLoaderSimple")
        if isinstance(node, dict):
            req = (node.get("input") or {}).get("required") if isinstance(node.get("input"), dict) else None
            ckpt_spec = req.get("ckpt_name") if isinstance(req, dict) else None
            if isinstance(ckpt_spec, list) and ckpt_spec:
                if isinstance(ckpt_spec[0], list):
                    raw_list = ckpt_spec[0]
                elif all(isinstance(x, str) for x in ckpt_spec):
                    raw_list = ckpt_spec
    names: list[str] = []
    seen: set[str] = set()
    for item in raw_list:
        if isinstance(item, str):
            clean = item.strip()
            if clean and clean not in seen:
                seen.add(clean)
                names.append(clean)
    return names


def fetch_image_models(
    app_settings: Mapping[str, Any] | None,
    *,
    base_url: str = "",
    cancel_event=None,
) -> tuple[list[str], str]:
    """Возвращает список доступных чекпоинтов/моделей генератора изображений."""
    cfg = dict(app_settings or {})
    provider = str(cfg.get("ai_image_provider") or "comfyui").strip().lower()
    if provider not in IMAGE_PROVIDERS:
        raise AiHttpError(f"Unsupported image provider: {provider}")

    url = _normalize_base_url(base_url or str(cfg.get("ai_image_base_url") or ""), DEFAULT_IMAGE_URLS[provider])
    if not url:
        raise AiHttpError(f"Missing base URL for {provider}")
    allow_local = _allow_local_for_provider(provider, LOCAL_IMAGE_PROVIDERS, cfg)
    timeout = min(15.0, _get_timeout(cfg, 15.0))

    if provider in ("comfyui", "comfyui_flux"):
        first_err: AiHttpError | None = None
        names: list[str] = []
        try:
            data = ai_http_json(
                f"{url}/object_info/CheckpointLoaderSimple",
                method="GET",
                timeout=timeout,
                allow_local=allow_local,
                cancel_event=cancel_event,
            )
            names = _extract_comfyui_checkpoint_names(data)
        except AiHttpError as e:
            first_err = e

        if not names:
            try:
                data2 = ai_http_json(
                    f"{url}/models/checkpoints",
                    method="GET",
                    timeout=timeout,
                    allow_local=allow_local,
                    cancel_event=cancel_event,
                )
                names = _extract_comfyui_checkpoint_names(data2)
            except AiHttpError:
                if first_err is not None:
                    raise first_err from None

        note = f"{len(names)} checkpoint(s) at {url}" if names else f"No checkpoints found at {url}"
        return names, note

    if provider in ("a1111", "forge"):
        data = ai_http_json(
            f"{url}/sdapi/v1/sd-models",
            method="GET",
            timeout=timeout,
            allow_local=allow_local,
            cancel_event=cancel_event,
        )
        names = []
        seen: set[str] = set()
        if isinstance(data, list):
            for item in data:
                if isinstance(item, dict):
                    val = str(item.get("title") or item.get("model_name") or "").strip()
                    if val and val not in seen:
                        seen.add(val)
                        names.append(val)
        note = f"{len(names)} checkpoint(s) at {url}" if names else f"No checkpoints found at {url}"
        return names, note

    return ["gpt-image-1", "dall-e-3", "dall-e-2"], "OpenAI Images models"


def chat_completion(
    app_settings: dict[str, Any],
    messages: list[dict[str, str]],
    *,
    json_mode: bool = False,
    temperature: float = 0.2,
    max_tokens: int | None = None,
    timeout: float | None = None,
    num_ctx: int | None = None,
    cancel_event=None,
) -> str:
    """Выполняет текстовый запрос к настроенному LLM-провайдеру и возвращает текст ответа."""
    cfg = app_settings or {}
    provider = str(cfg.get("ai_llm_provider") or "ollama").strip().lower()
    if provider not in LLM_PROVIDERS:
        raise AiHttpError(f"Unsupported LLM provider: {provider}")

    model = str(cfg.get("ai_llm_model") or "").strip()
    if not model:
        raise AiHttpError("LLM model name is not configured")

    base_url = _normalize_base_url(cfg.get("ai_llm_base_url", ""), DEFAULT_LLM_URLS[provider])
    if not base_url:
        raise AiHttpError(f"Missing base URL for {provider}")
    allow_local = _allow_local_for_provider(provider, LOCAL_LLM_PROVIDERS, cfg)
    api_key = resolve_ai_secret(cfg, "ai_llm_api_key", ENV_LLM_API_KEY)
    default_timeout = 180.0 if provider in LOCAL_LLM_PROVIDERS else 90.0
    eff_timeout = max(5.0, min(600.0, float(timeout))) if timeout is not None else _get_timeout(cfg, default_timeout)

    if provider == "ollama":
        eff_num_ctx: int | None = None
        if num_ctx is not None and int(num_ctx) > 0:
            eff_num_ctx = int(num_ctx)
        else:
            raw_ctx = str(cfg.get("ai_llm_num_ctx") or "").strip().lower()
            if raw_ctx.isdigit() and int(raw_ctx) > 0:
                eff_num_ctx = int(raw_ctx)

        options: dict[str, Any] = {"temperature": float(temperature)}
        if eff_num_ctx is not None:
            options["num_ctx"] = eff_num_ctx

        body: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": False,
            "options": options,
        }
        if json_mode:
            body["format"] = "json"
            # Disable extended thinking on reasoning models (Qwen3, DeepSeek-R1, etc.)
            # during structured JSON extraction to avoid 60s+ stalls and token exhaustion.
            body["think"] = False
        if max_tokens is not None:
            body["options"]["num_predict"] = int(max_tokens)
        try:
            resp = ai_http_json(
                f"{base_url}/api/chat",
                method="POST",
                payload=body,
                timeout=eff_timeout,
                allow_local=allow_local,
                cancel_event=cancel_event,
            )
        except AiHttpError as e:
            err_low = str(e).lower()
            if body.get("think") is False and e.status_code == 400 and "think" in err_low:
                body_fallback = {k: v for k, v in body.items() if k != "think"}
                resp = ai_http_json(
                    f"{base_url}/api/chat",
                    method="POST",
                    payload=body_fallback,
                    timeout=eff_timeout,
                    allow_local=allow_local,
                    cancel_event=cancel_event,
                )
            elif (
                e.status_code == 500
                and (eff_num_ctx is None or eff_num_ctx > 2048)
                and (
                    "outofmemory" in err_low
                    or "insufficient memory" in err_low
                    or "out of memory" in err_low
                )
            ):
                logger.warning("Ollama Metal/GPU OOM при num_ctx=%s — повтор с num_ctx=2048", eff_num_ctx or "auto")
                low_mem_opts = dict(body["options"])
                low_mem_opts["num_ctx"] = 2048
                if "num_predict" in low_mem_opts:
                    low_mem_opts["num_predict"] = min(int(low_mem_opts["num_predict"]), 900)
                body_low_mem = dict(body)
                body_low_mem["options"] = low_mem_opts
                resp = ai_http_json(
                    f"{base_url}/api/chat",
                    method="POST",
                    payload=body_low_mem,
                    timeout=eff_timeout,
                    allow_local=allow_local,
                    cancel_event=cancel_event,
                )
            else:
                raise
        if not isinstance(resp, dict):
            raise AiHttpError("Unexpected Ollama response format")
        msg = resp.get("message") or {}
        return str(msg.get("content") or "").strip()

    if provider == "gemini":
        if not api_key:
            raise AiHttpError("Missing Gemini API key")
        contents = []
        system_parts = []
        for m in messages:
            role = str(m.get("role") or "user").lower()
            text = str(m.get("content") or "")
            if role == "system":
                system_parts.append({"text": text})
            else:
                g_role = "model" if role == "assistant" else "user"
                contents.append({"role": g_role, "parts": [{"text": text}]})
        gen_cfg: dict[str, Any] = {"temperature": float(temperature)}
        if json_mode:
            gen_cfg["responseMimeType"] = "application/json"
        if max_tokens is not None:
            gen_cfg["maxOutputTokens"] = int(max_tokens)
        body = {"contents": contents, "generationConfig": gen_cfg}
        if system_parts:
            body["systemInstruction"] = {"parts": system_parts}
        safe_model = urllib.parse.quote(model, safe="")
        resp = ai_http_json(
            f"{base_url}/models/{safe_model}:generateContent",
            method="POST",
            payload=body,
            headers={"x-goog-api-key": api_key},
            timeout=eff_timeout,
            allow_local=False,
            cancel_event=cancel_event,
        )
        if not isinstance(resp, dict):
            raise AiHttpError("Unexpected Gemini response format")
        cands = resp.get("candidates") or []
        if not cands:
            raise AiHttpError("Gemini returned no candidates")
        parts = ((cands[0].get("content") or {}).get("parts")) or []
        return "".join(str(p.get("text") or "") for p in parts if isinstance(p, dict)).strip()

    headers: dict[str, str] = {}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    elif provider in ("openai", "openrouter"):
        raise AiHttpError(f"Missing API key for {provider}")

    body = {
        "model": model,
        "messages": messages,
        "temperature": float(temperature),
    }
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    if max_tokens is not None:
        body["max_tokens"] = int(max_tokens)

    resp = ai_http_json(
        f"{base_url}/chat/completions",
        method="POST",
        payload=body,
        headers=headers,
        timeout=eff_timeout,
        allow_local=allow_local,
        cancel_event=cancel_event,
    )
    if not isinstance(resp, dict):
        raise AiHttpError("Unexpected OpenAI-compatible response format")
    choices = resp.get("choices") or []
    if not choices:
        raise AiHttpError("LLM returned no choices")
    msg = choices[0].get("message") or {}
    return str(msg.get("content") or "").strip()


def _resolve_ollama_base_url(app_settings: Mapping[str, Any] | None, base_url: str = "") -> str:
    cfg = app_settings or {}
    raw = str(base_url or cfg.get("ai_llm_base_url") or "").strip()
    return _normalize_base_url(raw, DEFAULT_LLM_URLS["ollama"])


def _extract_ollama_voices(data: Mapping[str, Any]) -> list[str]:
    raw_voices = data.get("voices")
    if not isinstance(raw_voices, list):
        return []
    voices: list[str] = []
    seen: set[str] = set()
    for item in raw_voices:
        name = ""
        if isinstance(item, str):
            name = item.strip()
        elif isinstance(item, dict):
            for k in ("name", "id", "voice", "voice_id"):
                val = item.get(k)
                if isinstance(val, str) and val.strip():
                    name = val.strip()
                    break
        if name and name not in seen:
            seen.add(name)
            voices.append(name)
    return voices


def fetch_ollama_model_info(
    app_settings: Mapping[str, Any] | None,
    model: str,
    *,
    base_url: str = "",
    cancel_event=None,
) -> dict[str, Any]:
    """Запрашивает метаданные модели Ollama (capabilities, voices) через POST /api/show."""
    cfg = dict(app_settings or {})
    clean_model = str(model or "").strip()
    if not clean_model:
        raise AiHttpError("Ollama model name is empty")
    url = _resolve_ollama_base_url(cfg, base_url)
    allow_local = _allow_local_for_provider("ollama", LOCAL_LLM_PROVIDERS, cfg)
    timeout = min(15.0, _get_timeout(cfg, 15.0))
    data = ai_http_json(
        f"{url}/api/show",
        method="POST",
        payload={"model": clean_model},
        timeout=timeout,
        allow_local=allow_local,
        cancel_event=cancel_event,
    )
    if not isinstance(data, dict):
        raise AiHttpError("Unexpected Ollama /api/show response")
    raw_caps = data.get("capabilities")
    caps = [str(c).strip().lower() for c in raw_caps if str(c).strip()] if isinstance(raw_caps, list) else []
    voices = _extract_ollama_voices(data)
    return {
        "model": clean_model,
        "capabilities": caps,
        "voices": voices,
        "raw": data,
    }


def fetch_ollama_models(
    app_settings: Mapping[str, Any] | None,
    *,
    base_url: str = "",
    speech_only: bool = False,
    cancel_event=None,
) -> tuple[list[str], str]:
    """Возвращает список установленных моделей Ollama через GET /api/tags (с опциональным фильтром speech)."""
    cfg = dict(app_settings or {})
    url = _resolve_ollama_base_url(cfg, base_url)
    allow_local = _allow_local_for_provider("ollama", LOCAL_LLM_PROVIDERS, cfg)
    timeout = min(15.0, _get_timeout(cfg, 15.0))
    data = ai_http_json(
        f"{url}/api/tags",
        method="GET",
        timeout=timeout,
        allow_local=allow_local,
        cancel_event=cancel_event,
    )
    models = data.get("models") if isinstance(data, dict) else []
    names: list[str] = []
    seen: set[str] = set()
    for m in models or []:
        if isinstance(m, dict):
            name = str(m.get("name") or "").strip()
            if name and name not in seen:
                seen.add(name)
                names.append(name)

    if not speech_only:
        note = f"{len(names)} installed model(s) at {url}" if names else f"No models installed at {url}"
        return names, note

    speech_models: list[str] = []
    for name in names:
        try:
            info = fetch_ollama_model_info(cfg, name, base_url=url, cancel_event=cancel_event)
            if "speech" in info["capabilities"] or info["voices"]:
                speech_models.append(name)
        except AiHttpError:
            continue
    if speech_models:
        return speech_models, f"{len(speech_models)} speech model(s) at {url}"
    if names:
        return [], f"No speech models installed at {url} ({len(names)} other model(s) found)"
    return [], f"No models installed at {url}"


def pull_ollama_model(
    app_settings: Mapping[str, Any] | None,
    model: str,
    *,
    base_url: str = "",
    progress_cb: Callable[[str, int, int], None] | None = None,
    cancel_event=None,
) -> str:
    """Предварительно скачивает модель в Ollama через потоковый POST /api/pull."""
    cfg = dict(app_settings or {})
    clean_model = str(model or "").strip()
    if not clean_model:
        raise AiHttpError("Ollama model name is empty")
    url = _resolve_ollama_base_url(cfg, base_url)
    allow_local = _allow_local_for_provider("ollama", LOCAL_LLM_PROVIDERS, cfg)

    last_status = ""

    def _on_evt(evt: dict[str, Any]) -> None:
        nonlocal last_status
        st = str(evt.get("status") or "").strip()
        if st:
            last_status = st
        if progress_cb is not None:
            try:
                completed = int(evt.get("completed") or 0)
            except (TypeError, ValueError):
                completed = 0
            try:
                total = int(evt.get("total") or 0)
            except (TypeError, ValueError):
                total = 0
            progress_cb(st or last_status, completed, total)

    ai_http_ndjson_stream(
        f"{url}/api/pull",
        method="POST",
        payload={"model": clean_model, "stream": True},
        timeout=180.0,
        allow_local=allow_local,
        on_event=_on_evt,
        cancel_event=cancel_event,
    )
    return last_status or "success"
