"""TTS engine constants, data models, voice discovery, connection probing, and chunk synthesis.

Pure-Python headless module (zero PyQt6 imports) extracted from ``core/ai/tts.py``.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from core.ai.client import (
    ENV_LLM_API_KEY,
    fetch_ollama_model_info,
    fetch_ollama_models,
    resolve_ai_secret,
)
from core.ai.http import AiCancelledError, AiHttpError, ai_http_bytes, allow_local_endpoints
from core.ai.tts_voices import VoiceProfile, encode_profile_wav_base64, load_voice_profile
from core.logger import get_logger

logger = get_logger("ai_tts")


def _tts_hook(name: str, default: Any) -> Any:
    """Resolve a monkeypatchable symbol via ``core.ai.tts`` when loaded."""
    mod = sys.modules.get("core.ai.tts")
    return getattr(mod, name, default) if mod is not None else default


TTS_ENGINES = (
    "kokoro",
    "qwen3_tts",
    "f5_tts",
    "chatterbox",
    "xtts_v2",
    "ollama_tts",
    "piper",
    "silero",
    "edge_tts",
    "system",
)

OPENAI_COMPAT_TTS_ENGINES = ("kokoro", "qwen3_tts", "f5_tts", "chatterbox", "xtts_v2")

DEFAULT_TTS_URLS: dict[str, str] = {
    "kokoro": "http://localhost:8880",
    "qwen3_tts": "http://localhost:8880",
    "f5_tts": "http://localhost:7860",
    "chatterbox": "http://localhost:8004",
    "xtts_v2": "http://localhost:8000",
    "ollama_tts": "http://localhost:11434",
    "silero": "http://localhost:8010",
    "piper": "",
    "edge_tts": "",
    "system": "",
}

DEFAULT_TTS_MODELS: dict[str, str] = {
    "kokoro": "kokoro",
    "qwen3_tts": "qwen3-tts",
    "f5_tts": "F5TTS_v1_Base_v2",
    "chatterbox": "chatterbox",
    "xtts_v2": "tts-1-hd",
    "ollama_tts": "phonon",
    "silero": "",
    "piper": "",
    "edge_tts": "",
    "system": "",
}

DEFAULT_TTS_VOICES: dict[str, str] = {
    "kokoro": "af_heart",
    "qwen3_tts": "Ryan",
    "f5_tts": "default",
    "chatterbox": "default",
    "xtts_v2": "alloy",
    "ollama_tts": "default",
    "silero": "aidar",
    "edge_tts": "ru-RU-DmitryNeural",
    "piper": "",
    "system": "",
}

QWEN3_CUSTOMVOICE_SPEAKERS: tuple[str, ...] = (
    "Ryan",
    "Vivian",
    "Serena",
    "Aiden",
    "Ono_Anna",
    "Sohee",
    "Uncle_Fu",
    "Dylan",
    "Eric",
)

DEFAULT_TTS_CHUNK_CHARS: dict[str, int] = {
    "kokoro": 900,
    "qwen3_tts": 420,
    "f5_tts": 300,
    "chatterbox": 350,
    "xtts_v2": 320,
    "ollama_tts": 900,
    "piper": 900,
    "silero": 750,
    "edge_tts": 900,
    "system": 900,
}

_ENGINE_LABELS: dict[str, str] = {
    "kokoro": "Kokoro TTS",
    "qwen3_tts": "Qwen3-TTS",
    "f5_tts": "F5-TTS Russian",
    "chatterbox": "Chatterbox TTS",
    "xtts_v2": "XTTS v2 / OpenedAI-Speech",
    "ollama_tts": "Ollama TTS",
}

TTS_BITRATES = ("48k", "64k", "96k", "128k")
TTS_MODES = ("standard", "professional")

_EXTRA_BIN_DIRS = (
    "/opt/homebrew/bin",
    "/usr/local/bin",
    "/usr/bin",
)


class TtsError(RuntimeError):
    """Raised when TTS synthesis or M4B assembly fails."""


@dataclass(frozen=True)
class AudiobookChapter:
    """Single synthesized chapter with millisecond boundaries."""

    index: int
    title: str
    start_ms: int
    end_ms: int


@dataclass(frozen=True)
class AudiobookProgress:
    """Detailed progress snapshot for audiobook synthesis and M4B muxing."""

    stage: str  # "synthesizing" | "cached" | "muxing" | "done"
    chapter_index: int
    chapters_total: int
    chapter_title: str
    chunk_index: int
    chapter_chunks: int
    chunks_done: int
    chunks_total: int
    percent: float
    elapsed_sec: float
    eta_sec: float | None = None


@dataclass(frozen=True)
class AudiobookResult:
    """Result summary of an M4B audiobook export."""

    output_path: Path
    engine: str
    chapters: list[AudiobookChapter]
    total_duration_ms: int
    has_cover: bool
    used_cover_studio: bool = False
    resumed_chapters: int = 0


def _find_binary(name: str) -> str:
    found = shutil.which(name)
    if found:
        return found
    if os.name != "nt":
        for d in _EXTRA_BIN_DIRS:
            cand = os.path.join(d, name)
            if os.path.isfile(cand) and os.access(cand, os.X_OK):
                return cand
    return ""


def find_ffmpeg_binary() -> str:
    """Locate the ``ffmpeg`` binary on PATH or standard macOS/Linux locations."""
    return _find_binary("ffmpeg")


def find_ffprobe_binary() -> str:
    """Locate the ``ffprobe`` binary on PATH or standard macOS/Linux locations."""
    return _find_binary("ffprobe")


def _allow_local(app_settings: Mapping[str, Any] | None) -> bool:
    return allow_local_endpoints(app_settings)


def _is_loopback_url(url: str) -> bool:
    try:
        host = (urllib.parse.urlparse(url).hostname or "").strip().lower()
    except ValueError:
        return False
    return host in ("localhost", "127.0.0.1", "::1")


def _is_setting_true(cfg: Mapping[str, Any], key: str, default: bool = False) -> bool:
    raw = cfg.get(key)
    if raw is None:
        return default
    if isinstance(raw, bool):
        return raw
    return str(raw).strip().lower() in ("true", "1", "yes")


def _float_setting(cfg: Mapping[str, Any], key: str, default: float, lo: float, hi: float) -> float:
    try:
        val = float(cfg.get(key, default))
    except (TypeError, ValueError):
        val = default
    return max(lo, min(hi, val))


def _extract_voice_names_from_json(payload: Any) -> list[str]:
    """Extract unique voice identifiers from heterogeneous TTS server JSON payloads."""
    raw_items: list[Any] = []
    if isinstance(payload, list):
        raw_items = payload
    elif isinstance(payload, dict):
        for key in ("voices", "speakers", "data", "models", "predefined_voices"):
            val = payload.get(key)
            if isinstance(val, list):
                raw_items = val
                break
    voices: list[str] = []
    seen: set[str] = set()
    for item in raw_items:
        name = ""
        if isinstance(item, str):
            name = item.strip()
        elif isinstance(item, dict):
            for k in ("id", "voice_id", "name", "display_name", "filename", "speaker"):
                v = item.get(k)
                if isinstance(v, str) and v.strip():
                    name = v.strip()
                    break
        if name and name not in seen:
            seen.add(name)
            voices.append(name)
    return voices


def fetch_tts_voices(
    app_settings: Mapping[str, Any] | None = None,
    *,
    engine: str = "",
    base_url: str = "",
) -> tuple[list[str], str]:
    """Query available voices from the configured TTS backend.

    Returns ``(voices, note)`` where ``voices`` is a deduplicated list of voice IDs.
    """
    cfg = dict(app_settings or {})
    eng = (engine or str(cfg.get("ai_tts_engine") or "kokoro")).strip().lower()
    if eng not in TTS_ENGINES:
        return [], f"Unknown TTS engine: {eng}"

    http_bytes = _tts_hook("ai_http_bytes", ai_http_bytes)

    if eng in OPENAI_COMPAT_TTS_ENGINES:
        url = (base_url or str(cfg.get("ai_tts_base_url") or DEFAULT_TTS_URLS.get(eng, ""))).strip().rstrip("/")
        if not url:
            return [], "TTS server URL is empty"
        headers: dict[str, str] = {}
        api_key = resolve_ai_secret(cfg, "ai_llm_api_key", ENV_LLM_API_KEY)
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        eff_model = str(cfg.get("ai_tts_model") or DEFAULT_TTS_MODELS.get(eng, "")).strip()
        model_q = f"/v1/audio/voices?model={urllib.parse.quote(eff_model, safe='')}" if eff_model else ""
        if eng == "chatterbox":
            probes = ("/get_predefined_voices", "/v1/audio/voices", "/v1/voices", "/voices", "/v1/models")
        elif eng == "qwen3_tts":
            probes = tuple(p for p in (model_q, "/v1/audio/voices", "/v1/voices", "/voices") if p)
        else:
            probes = tuple(
                p for p in (model_q, "/v1/audio/voices", "/v1/voices", "/voices", "/get_predefined_voices", "/v1/models") if p
            )
        for path in probes:
            try:
                _st, _hdrs, raw = http_bytes(
                    f"{url}{path}",
                    method="GET",
                    headers=headers,
                    timeout=8.0,
                    allow_local=_allow_local(cfg),
                )
                parsed = json.loads(raw.decode("utf-8", errors="replace"))
                voices = _extract_voice_names_from_json(parsed)
                if voices:
                    return voices, f"{len(voices)} voice(s) from {path}"
            except (AiHttpError, ValueError, TypeError):
                continue
        if eng == "qwen3_tts":
            return list(QWEN3_CUSTOMVOICE_SPEAKERS), "Built-in Qwen3-TTS CustomVoice speakers"
        return [], f"No voice list endpoint found at {url}"

    if eng == "ollama_tts":
        url = (base_url or str(cfg.get("ai_tts_base_url") or DEFAULT_TTS_URLS["ollama_tts"])).strip().rstrip("/")
        if not url:
            return [], "Ollama TTS server URL is empty"
        eff_model = str(cfg.get("ai_tts_model") or DEFAULT_TTS_MODELS["ollama_tts"]).strip() or "phonon"
        ollama_info = _tts_hook("fetch_ollama_model_info", fetch_ollama_model_info)
        try:
            info = ollama_info(cfg, eff_model, base_url=url)
        except AiHttpError as e:
            return [], f"Ollama model '{eff_model}' unavailable at {url}: {e}"
        voices = info.get("voices") or []
        if voices:
            return voices, f"{len(voices)} voice(s) for Ollama model '{eff_model}'"
        return ["default"], f"Ollama model '{eff_model}' (using default voice)"

    if eng == "silero":
        url = (base_url or str(cfg.get("ai_tts_base_url") or DEFAULT_TTS_URLS["silero"])).strip().rstrip("/")
        if url:
            for path in ("/speakers", "/v1/audio/voices"):
                try:
                    _st, _hdrs, raw = http_bytes(
                        f"{url}{path}",
                        method="GET",
                        timeout=8.0,
                        allow_local=_allow_local(cfg),
                    )
                    parsed = json.loads(raw.decode("utf-8", errors="replace"))
                    voices = _extract_voice_names_from_json(parsed)
                    if voices:
                        return voices, f"{len(voices)} speaker(s) from {path}"
                except (AiHttpError, ValueError, TypeError):
                    continue
        return ["aidar", "baya", "kseniya", "xenia", "eugene"], "Default Silero Russian speakers"

    if eng == "edge_tts":
        return [
            "ru-RU-DmitryNeural",
            "ru-RU-SvetlanaNeural",
            "en-US-AriaNeural",
            "en-US-GuyNeural",
            "en-GB-SoniaNeural",
            "en-GB-RyanNeural",
        ], "Built-in Edge-TTS Russian & English voices"

    if eng == "system" and sys.platform == "darwin":
        say_bin = _find_binary("say")
        if say_bin:
            try:
                res = subprocess.run([say_bin, "-v", "?"], capture_output=True, text=True, timeout=5, check=False)
                if res.returncode == 0 and res.stdout:
                    names: list[str] = []
                    seen: set[str] = set()
                    for line in res.stdout.splitlines():
                        parts = line.strip().split()
                        if parts:
                            vname = parts[0]
                            if vname not in seen:
                                seen.add(vname)
                                names.append(vname)
                    if names:
                        return names, f"{len(names)} macOS say voice(s)"
            except Exception as e:
                logger.debug("Failed to list macOS say voices: %s", e)

    return [], "Voice list is not supported for this engine"


def test_tts_connection(app_settings: Mapping[str, Any] | None = None) -> tuple[bool, str]:
    """Verify configured TTS engine and ``ffmpeg`` availability."""
    cfg = dict(app_settings or {})
    engine = str(cfg.get("ai_tts_engine") or "kokoro").strip().lower()
    if engine not in TTS_ENGINES:
        return False, f"Unknown TTS engine: {engine}"

    ffmpeg_bin = _tts_hook("find_ffmpeg_binary", find_ffmpeg_binary)()
    ffmpeg_note = f"ffmpeg: {ffmpeg_bin}" if ffmpeg_bin else "ffmpeg: NOT FOUND (install ffmpeg for .m4b export)"
    http_bytes = _tts_hook("ai_http_bytes", ai_http_bytes)

    if engine in OPENAI_COMPAT_TTS_ENGINES:
        label = _ENGINE_LABELS.get(engine, engine)
        base_url = str(cfg.get("ai_tts_base_url") or DEFAULT_TTS_URLS[engine]).strip().rstrip("/")
        if not base_url:
            return False, f"{label} base URL is empty"
        headers: dict[str, str] = {}
        api_key = resolve_ai_secret(cfg, "ai_llm_api_key", ENV_LLM_API_KEY)
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        probes = (
            ("/get_predefined_voices", "/v1/audio/voices", "/v1/models", "/health")
            if engine == "chatterbox"
            else ("/v1/models", "/health", "/v1/audio/voices", "/v1/voices")
            if engine == "qwen3_tts"
            else ("/v1/audio/voices", "/v1/models", "/health", "/v1/voices")
        )
        for probe_path in probes:
            try:
                status, _hdrs, _raw = http_bytes(
                    f"{base_url}{probe_path}",
                    method="GET",
                    headers=headers,
                    timeout=8.0,
                    allow_local=_allow_local(cfg),
                )
                return bool(ffmpeg_bin), f"{label} OK ({status}) · {ffmpeg_note}"
            except AiHttpError:
                continue
        return False, f"{label} server unreachable at {base_url} · {ffmpeg_note}"

    if engine == "ollama_tts":
        base_url = str(cfg.get("ai_tts_base_url") or DEFAULT_TTS_URLS["ollama_tts"]).strip().rstrip("/")
        if not base_url:
            return False, "Ollama TTS base URL is empty"
        eff_model = str(cfg.get("ai_tts_model") or DEFAULT_TTS_MODELS["ollama_tts"]).strip() or "phonon"
        ollama_models = _tts_hook("fetch_ollama_models", fetch_ollama_models)
        ollama_info = _tts_hook("fetch_ollama_model_info", fetch_ollama_model_info)
        try:
            installed, _note = ollama_models(cfg, base_url=base_url, speech_only=False)
        except AiHttpError as e:
            return False, f"Ollama TTS unreachable at {base_url}: {e} · {ffmpeg_note}"
        installed_low = {m.lower() for m in installed}
        eff_low = eff_model.lower()
        is_installed = eff_low in installed_low or f"{eff_low}:latest" in installed_low
        if not is_installed:
            return (
                False,
                f"Ollama OK ({len(installed)} model(s)), but speech model '{eff_model}' is not installed "
                f"(run Pull or 'ollama pull {eff_model}') · {ffmpeg_note}",
            )
        voices_count = 0
        has_speech_cap = True
        try:
            info = ollama_info(cfg, eff_model, base_url=base_url)
            voices_count = len(info.get("voices") or [])
            caps = info.get("capabilities") or []
            if caps:
                has_speech_cap = "speech" in caps
        except AiHttpError:
            pass
        if not has_speech_cap:
            return (
                False,
                f"Ollama model '{eff_model}' is installed, but does not report 'speech' capability · {ffmpeg_note}",
            )
        voice_note = f", {voices_count} voice(s)" if voices_count else ""
        return bool(ffmpeg_bin), f"Ollama TTS OK (model '{eff_model}'{voice_note}) · {ffmpeg_note}"

    if engine == "silero":
        base_url = str(cfg.get("ai_tts_base_url") or DEFAULT_TTS_URLS["silero"]).strip().rstrip("/")
        if not base_url:
            return False, "Silero TTS base URL is empty"
        for probe_path in ("/health", "/speakers", "/"):
            try:
                status, _hdrs, _raw = http_bytes(
                    f"{base_url}{probe_path}",
                    method="GET",
                    timeout=8.0,
                    allow_local=_allow_local(cfg),
                )
                return bool(ffmpeg_bin), f"Silero TTS OK ({status}) · {ffmpeg_note}"
            except AiHttpError:
                continue
        return False, f"Silero TTS server unreachable at {base_url} · {ffmpeg_note}"

    if engine == "piper":
        piper_bin = _find_binary("piper")
        model_path = str(cfg.get("ai_tts_model") or "").strip()
        if not piper_bin:
            return False, f"piper binary not found in PATH · {ffmpeg_note}"
        if not model_path or not os.path.isfile(model_path):
            return False, f"piper found ({piper_bin}), but .onnx model file is missing · {ffmpeg_note}"
        return bool(ffmpeg_bin), f"Piper OK ({piper_bin}) · {ffmpeg_note}"

    if engine == "edge_tts":
        edge_bin = _find_binary("edge-tts")
        if edge_bin:
            return bool(ffmpeg_bin), f"edge-tts CLI OK ({edge_bin}) · {ffmpeg_note}"
        try:
            import importlib.util

            if importlib.util.find_spec("edge_tts") is not None:
                return bool(ffmpeg_bin), f"edge-tts Python module OK · {ffmpeg_note}"
        except Exception as e:
            logger.debug("edge_tts spec check failed: %s", e)
        return False, f"edge-tts not installed (pip install edge-tts) · {ffmpeg_note}"

    # system TTS
    if sys.platform == "darwin":
        say_bin = _find_binary("say")
        if say_bin:
            return bool(ffmpeg_bin), f"macOS say OK ({say_bin}) · {ffmpeg_note}"
        return False, f"macOS say not found · {ffmpeg_note}"
    if os.name == "nt":
        ps_bin = _find_binary("powershell") or _find_binary("pwsh")
        if ps_bin:
            return bool(ffmpeg_bin), f"Windows System.Speech OK · {ffmpeg_note}"
        return False, f"PowerShell not found · {ffmpeg_note}"
    espeak_bin = _find_binary("espeak-ng") or _find_binary("espeak")
    if espeak_bin:
        return bool(ffmpeg_bin), f"Linux espeak OK ({espeak_bin}) · {ffmpeg_note}"
    return False, f"espeak-ng / espeak not found · {ffmpeg_note}"


def _run_subprocess_cancellable(
    cmd: list[str],
    *,
    stdin_bytes: bytes | None = None,
    cancel_event: threading.Event | None = None,
    timeout: float = 300.0,
    env: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess[bytes]:
    if cancel_event is not None and cancel_event.is_set():
        raise AiCancelledError("TTS operation cancelled")
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE if stdin_bytes is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=dict(env) if env is not None else None,
        creationflags=creationflags,
    )
    out_chunks: list[bytes] = []
    err_chunks: list[bytes] = []

    def _drain(stream, bucket: list[bytes]) -> None:
        if stream is None:
            return
        try:
            while True:
                chunk = stream.read(65536)
                if not chunk:
                    break
                bucket.append(chunk)
        except OSError:
            pass

    t_out = threading.Thread(target=_drain, args=(proc.stdout, out_chunks), daemon=True)
    t_err = threading.Thread(target=_drain, args=(proc.stderr, err_chunks), daemon=True)
    t_out.start()
    t_err.start()

    try:
        if stdin_bytes is not None and proc.stdin is not None:
            try:
                proc.stdin.write(stdin_bytes)
            except (BrokenPipeError, OSError):
                pass
            finally:
                try:
                    proc.stdin.close()
                except OSError:
                    pass
        deadline = time.monotonic() + float(timeout)
        step = 0.15
        while proc.poll() is None:
            if cancel_event is not None and cancel_event.is_set():
                proc.terminate()
                try:
                    proc.wait(timeout=3.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=2.0)
                raise AiCancelledError("TTS operation cancelled")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                proc.kill()
                try:
                    proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    pass
                raise TtsError(f"Subprocess timed out after {int(timeout)}s: {cmd[0]}")
            wait_for = min(step, remaining)
            if cancel_event is not None:
                cancel_event.wait(wait_for)
            else:
                time.sleep(wait_for)
        t_out.join(timeout=2.0)
        t_err.join(timeout=2.0)
        return subprocess.CompletedProcess(cmd, proc.returncode or 0, b"".join(out_chunks), b"".join(err_chunks))
    finally:
        if proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                try:
                    proc.kill()
                    proc.wait(timeout=2.0)
                except OSError:
                    pass
            except OSError:
                pass
        t_out.join(timeout=1.0)
        t_err.join(timeout=1.0)
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass


def _validate_cli_voice_name(voice: str) -> str:
    """Validate a voice name before passing it as a CLI flag argument."""
    clean = str(voice or "").strip()
    if not clean:
        return ""
    if clean.startswith("-") or any(ch in clean for ch in ("\x00", "\r", "\n")):
        raise TtsError(f"Unsafe TTS voice name rejected: {clean!r}")
    return clean


def synthesize_text_chunk(
    text: str,
    out_dir: Path,
    chunk_stem: str,
    *,
    engine: str = "kokoro",
    app_settings: Mapping[str, Any] | None = None,
    voice: str = "",
    model: str = "",
    speed: float = 1.0,
    lang: str = "ru",
    voice_profile: VoiceProfile | None = None,
    voices_dir: str | Path | None = None,
    instruct: str = "",
    exaggeration: float | None = None,
    cfg_weight: float | None = None,
    use_ruaccent: bool | None = None,
    cancel_event: threading.Event | None = None,
) -> Path:
    """Synthesize a single text chunk to an audio file (WAV/MP3/AIFF) in ``out_dir``."""
    if cancel_event is not None and cancel_event.is_set():
        raise AiCancelledError("TTS synthesis cancelled")
    cfg = dict(app_settings or {})
    eng = (engine or cfg.get("ai_tts_engine") or "kokoro").strip().lower()
    if eng not in TTS_ENGINES:
        raise TtsError(f"Unsupported TTS engine: {eng}")
    eff_voice = (voice or str(cfg.get("ai_tts_voice") or "") or DEFAULT_TTS_VOICES.get(eng, "")).strip()
    eff_model = (model or str(cfg.get("ai_tts_model") or "") or DEFAULT_TTS_MODELS.get(eng, "")).strip()
    eff_speed = max(0.5, min(2.0, float(speed or 1.0)))

    eff_profile = voice_profile
    if eff_profile is None and voices_dir:
        prof_slug = str(cfg.get("ai_tts_voice_profile") or "").strip()
        if prof_slug:
            eff_profile = load_voice_profile(voices_dir, prof_slug)

    eff_instruct = (instruct or str(cfg.get("ai_tts_instruct") or "")).strip()
    eff_exag = (
        max(0.0, min(1.5, float(exaggeration)))
        if exaggeration is not None
        else _float_setting(cfg, "ai_tts_exaggeration", 0.5, 0.0, 1.5)
    )
    eff_cfg_w = (
        max(0.0, min(1.0, float(cfg_weight)))
        if cfg_weight is not None
        else _float_setting(cfg, "ai_tts_cfg_weight", 0.5, 0.0, 1.0)
    )

    http_bytes = _tts_hook("ai_http_bytes", ai_http_bytes)
    run_subproc = _tts_hook("_run_subprocess_cancellable", _run_subprocess_cancellable)

    if eng in OPENAI_COMPAT_TTS_ENGINES:
        label = _ENGINE_LABELS.get(eng, eng)
        base_url = str(cfg.get("ai_tts_base_url") or DEFAULT_TTS_URLS[eng]).strip().rstrip("/")
        if not base_url:
            raise TtsError(f"{label} base URL is not configured")
        headers: dict[str, str] = {}
        api_key = resolve_ai_secret(cfg, "ai_llm_api_key", ENV_LLM_API_KEY)
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        eff_model_str = eff_model or DEFAULT_TTS_MODELS.get(eng, "kokoro")
        model_low = eff_model_str.lower()
        is_qwen_customvoice = eng == "qwen3_tts" and "customvoice" in model_low
        is_qwen_mlx = eng == "qwen3_tts" and "mlx" in model_low
        use_profile = eff_profile if (eff_profile is not None and not is_qwen_customvoice) else None
        if eff_profile is not None and is_qwen_customvoice:
            logger.debug(
                "Ignoring voice clone profile %r for Qwen3-TTS CustomVoice model %r",
                eff_profile.name,
                eff_model_str,
            )
        default_voice_field = eff_voice or DEFAULT_TTS_VOICES.get(eng, "af_heart")
        voice_field = default_voice_field
        if (
            use_profile is not None
            and eng == "qwen3_tts"
            and not is_qwen_mlx
            and not (voice or str(cfg.get("ai_tts_voice") or "").strip())
        ):
            voice_field = f"clone:{use_profile.name}"
        payload: dict[str, Any] = {
            "model": eff_model_str,
            "input": text,
            "voice": voice_field,
            "speed": eff_speed,
            "response_format": "wav",
        }
        if eng in ("qwen3_tts", "f5_tts", "chatterbox", "xtts_v2") and lang:
            payload["language"] = lang.split("-")[0].lower()
        if eng == "qwen3_tts" and eff_instruct:
            payload["instruct"] = eff_instruct
        if eng == "chatterbox":
            payload["exaggeration"] = eff_exag
            payload["cfg_weight"] = eff_cfg_w
        if eng == "f5_tts":
            payload["ruaccent"] = (
                _is_setting_true(cfg, "ai_tts_ruaccent", False)
                if use_ruaccent is None
                else bool(use_ruaccent)
            )
        sent_ref_as_b64 = False
        if use_profile is not None and eng in ("qwen3_tts", "f5_tts", "chatterbox", "xtts_v2"):
            if is_qwen_mlx and _is_loopback_url(base_url) and use_profile.wav_path.is_file():
                payload["ref_audio"] = str(use_profile.wav_path)
            else:
                payload["ref_audio"] = encode_profile_wav_base64(use_profile)
                sent_ref_as_b64 = True
            if use_profile.ref_text:
                payload["ref_text"] = use_profile.ref_text
        headers["Content-Type"] = "application/json; charset=utf-8"
        try:
            _status, resp_hdrs, body = http_bytes(
                f"{base_url}/v1/audio/speech",
                method="POST",
                data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                headers=headers,
                timeout=180.0,
                allow_local=_allow_local(cfg),
                max_bytes=64 * 1024 * 1024,
                cancel_event=cancel_event,
            )
        except AiHttpError as exc:
            if (
                sent_ref_as_b64
                and use_profile is not None
                and eng == "qwen3_tts"
                and _is_loopback_url(base_url)
                and use_profile.wav_path.is_file()
                and "reference audio file not found" in str(exc).lower()
            ):
                logger.debug(
                    "Retrying Qwen3-TTS request with local ref_audio path %s after HTTP 400",
                    use_profile.wav_path,
                )
                payload["ref_audio"] = str(use_profile.wav_path)
                if str(payload.get("voice") or "").startswith("clone:"):
                    payload["voice"] = default_voice_field
                _status, resp_hdrs, body = http_bytes(
                    f"{base_url}/v1/audio/speech",
                    method="POST",
                    data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                    headers=headers,
                    timeout=180.0,
                    allow_local=_allow_local(cfg),
                    max_bytes=64 * 1024 * 1024,
                    cancel_event=cancel_event,
                )
            else:
                raise
        ctype = str(resp_hdrs.get("content-type") or "").lower()
        ext = ".mp3" if "mpeg" in ctype else ".wav"
        out_path = out_dir / f"{chunk_stem}{ext}"
        out_path.write_bytes(body)
        return out_path

    if eng == "ollama_tts":
        base_url = str(cfg.get("ai_tts_base_url") or DEFAULT_TTS_URLS["ollama_tts"]).strip().rstrip("/")
        if not base_url:
            raise TtsError("Ollama TTS base URL is not configured")
        # Ollama /v1/audio/speech strictly rejects unsupported fields (speed, instructions, language) with HTTP 400.
        payload = {
            "model": eff_model or DEFAULT_TTS_MODELS["ollama_tts"],
            "input": text,
            "voice": eff_voice or DEFAULT_TTS_VOICES["ollama_tts"],
            "response_format": "wav",
        }
        _status, _resp_hdrs, body = http_bytes(
            f"{base_url}/v1/audio/speech",
            method="POST",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json; charset=utf-8"},
            timeout=180.0,
            allow_local=_allow_local(cfg),
            max_bytes=64 * 1024 * 1024,
            cancel_event=cancel_event,
        )
        out_path = out_dir / f"{chunk_stem}.wav"
        out_path.write_bytes(body)
        return out_path

    if eng == "silero":
        base_url = str(cfg.get("ai_tts_base_url") or DEFAULT_TTS_URLS["silero"]).strip().rstrip("/")
        if not base_url:
            raise TtsError("Silero TTS base URL is not configured")
        payload = {
            "text": text,
            "speaker": eff_voice or "aidar",
            "language": (lang or "ru").split("-")[0],
            "sample_rate": 24000,
            "speed": eff_speed,
        }
        _status, _resp_hdrs, body = http_bytes(
            f"{base_url}/tts",
            method="POST",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json; charset=utf-8"},
            timeout=120.0,
            allow_local=_allow_local(cfg),
            max_bytes=64 * 1024 * 1024,
            cancel_event=cancel_event,
        )
        out_path = out_dir / f"{chunk_stem}.wav"
        out_path.write_bytes(body)
        return out_path

    if eng == "piper":
        piper_bin = _find_binary("piper")
        if not piper_bin:
            raise TtsError("piper binary not found in PATH")
        if not eff_model or not os.path.isfile(eff_model):
            raise TtsError(f"Piper .onnx model file not found: {eff_model!r}")
        resolved_model = str(Path(eff_model).resolve())
        if resolved_model.startswith("-"):
            raise TtsError(f"Unsafe Piper model path rejected: {resolved_model!r}")
        out_path = out_dir / f"{chunk_stem}.wav"
        cmd = [piper_bin, "--model", resolved_model, "--output_file", str(out_path)]
        if abs(eff_speed - 1.0) > 0.02:
            cmd.extend(["--length_scale", f"{1.0 / eff_speed:.2f}"])
        res = run_subproc(cmd, stdin_bytes=text.encode("utf-8"), cancel_event=cancel_event)
        if res.returncode != 0 or not out_path.is_file():
            err_txt = (res.stderr or b"").decode("utf-8", errors="replace").strip()
            raise TtsError(f"Piper failed (exit {res.returncode}): {err_txt}")
        return out_path

    if eng == "edge_tts":
        out_path = out_dir / f"{chunk_stem}.mp3"
        rate_pct = int(round((eff_speed - 1.0) * 100))
        rate_str = f"{rate_pct:+d}%"
        use_voice = _validate_cli_voice_name(
            eff_voice or ("ru-RU-DmitryNeural" if (lang or "ru").startswith("ru") else "en-US-AriaNeural")
        )
        edge_bin = _find_binary("edge-tts")
        if edge_bin:
            txt_file = out_dir / f"{chunk_stem}.txt"
            txt_file.write_text(text, encoding="utf-8")
            try:
                cmd = [
                    edge_bin,
                    "--voice",
                    use_voice,
                    "--rate",
                    rate_str,
                    "--file",
                    str(txt_file),
                    "--write-media",
                    str(out_path),
                ]
                res = run_subproc(cmd, cancel_event=cancel_event)
            finally:
                try:
                    txt_file.unlink()
                except OSError:
                    pass
            if res.returncode != 0 or not out_path.is_file():
                err_txt = (res.stderr or b"").decode("utf-8", errors="replace").strip()
                raise TtsError(f"edge-tts failed (exit {res.returncode}): {err_txt}")
            return out_path
        try:
            import asyncio

            import edge_tts  # type: ignore[import-not-found]
        except ImportError as e:
            raise TtsError("edge-tts is not installed (run: pip install edge-tts)") from e
        comm = edge_tts.Communicate(text, voice=use_voice, rate=rate_str)
        asyncio.run(comm.save(str(out_path)))
        return out_path

    # Built-in OS System TTS
    if sys.platform == "darwin":
        say_bin = _find_binary("say")
        if not say_bin:
            raise TtsError("macOS 'say' utility not found")
        out_path = out_dir / f"{chunk_stem}.aiff"
        cmd = [say_bin, "-o", str(out_path)]
        if eff_voice:
            cmd.extend(["-v", _validate_cli_voice_name(eff_voice)])
        if abs(eff_speed - 1.0) > 0.02:
            cmd.extend(["-r", str(int(round(180 * eff_speed)))])
        res = run_subproc(cmd, stdin_bytes=text.encode("utf-8"), cancel_event=cancel_event)
        if res.returncode != 0 or not out_path.is_file():
            err_txt = (res.stderr or b"").decode("utf-8", errors="replace").strip()
            raise TtsError(f"macOS say failed (exit {res.returncode}): {err_txt}")
        return out_path

    if os.name == "nt":
        ps_bin = _find_binary("powershell") or _find_binary("pwsh")
        if not ps_bin:
            raise TtsError("PowerShell not found for Windows System.Speech TTS")
        out_path = out_dir / f"{chunk_stem}.wav"
        txt_file = out_dir / f"{chunk_stem}.txt"
        txt_file.write_text(text, encoding="utf-8")
        rate_val = max(-10, min(10, int(round((eff_speed - 1.0) * 6))))
        ps_script = (
            "Add-Type -AssemblyName System.Speech; "
            "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
            "$s.Rate = [int]$env:FBC_TTS_RATE; "
            "if ($env:FBC_TTS_VOICE) { $s.SelectVoice($env:FBC_TTS_VOICE); } "
            "$s.SetOutputToWaveFile($env:FBC_TTS_OUT); "
            "$s.Speak([System.IO.File]::ReadAllText($env:FBC_TTS_TXT, [System.Text.Encoding]::UTF8)); "
            "$s.Dispose();"
        )
        ps_env = dict(os.environ)
        ps_env["FBC_TTS_RATE"] = str(rate_val)
        ps_env["FBC_TTS_VOICE"] = eff_voice
        ps_env["FBC_TTS_OUT"] = str(out_path)
        ps_env["FBC_TTS_TXT"] = str(txt_file)
        res = run_subproc(
            [ps_bin, "-NoProfile", "-NonInteractive", "-Command", ps_script],
            cancel_event=cancel_event,
            env=ps_env,
        )
        if res.returncode != 0 or not out_path.is_file():
            err_txt = (res.stderr or b"").decode("utf-8", errors="replace").strip()
            raise TtsError(f"Windows System.Speech failed (exit {res.returncode}): {err_txt}")
        return out_path

    espeak_bin = _find_binary("espeak-ng") or _find_binary("espeak")
    if not espeak_bin:
        raise TtsError("No system TTS found (install espeak-ng, piper, or configure Kokoro/Silero)")
    out_path = out_dir / f"{chunk_stem}.wav"
    cmd = [espeak_bin, "-w", str(out_path)]
    if eff_voice:
        cmd.extend(["-v", _validate_cli_voice_name(eff_voice)])
    if abs(eff_speed - 1.0) > 0.02:
        cmd.extend(["-s", str(int(round(165 * eff_speed)))])
    res = run_subproc(cmd, stdin_bytes=text.encode("utf-8"), cancel_event=cancel_event)
    if res.returncode != 0 or not out_path.is_file():
        err_txt = (res.stderr or b"").decode("utf-8", errors="replace").strip()
        raise TtsError(f"espeak failed (exit {res.returncode}): {err_txt}")
    return out_path
