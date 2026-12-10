"""Local TTS -> M4B audiobook exporter for FBC GUI (Module 10).

Pure-Python headless module (zero PyQt6 imports) supporting optional neural/local TTS
backends (Kokoro-FastAPI / OpenAI-compatible, Qwen3-TTS, Chatterbox Multilingual,
XTTS v2 / OpenedAI-Speech, Piper CLI, Silero HTTP API, Edge-TTS, and built-in OS
System TTS) and chaptered ``.m4b`` assembly via ``ffmpeg`` with embedded cover art
(including automatic Cover Studio fallback), Russian text normalization, adaptive
chunking, paragraph pauses, and EBU R128 ``loudnorm`` normalization.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import wave
from collections.abc import Callable, Mapping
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
from core.ai.xray import ChapterChunk, extract_fb2_chapters
from core.fb2_processor import extract_cover_from_fb2, parse_metadata
from core.fs_utils import atomic_replace
from core.logger import get_logger

logger = get_logger("ai_tts")

__all__ = [
    "AudiobookChapter",
    "AudiobookProgress",
    "AudiobookResult",
    "DEFAULT_TTS_CHUNK_CHARS",
    "DEFAULT_TTS_MODELS",
    "DEFAULT_TTS_URLS",
    "DEFAULT_TTS_VOICES",
    "OPENAI_COMPAT_TTS_ENGINES",
    "TTS_BITRATES",
    "TTS_ENGINES",
    "TTS_MODES",
    "TtsError",
    "build_ffmetadata",
    "convert_plus_accents_to_combining",
    "export_book_to_m4b",
    "fetch_tts_voices",
    "find_ffmpeg_binary",
    "find_ffprobe_binary",
    "make_silence_wav",
    "measure_audio_duration_ms",
    "normalize_russian_text_for_tts",
    "parse_chapter_selection",
    "split_text_for_tts",
    "synthesize_text_chunk",
    "test_tts_connection",
]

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

_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?…])\s+")

_RU_ABBREV_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bи\s+т\.\s*д\.", re.IGNORECASE), "и так далее"),
    (re.compile(r"\bт\.\s*д\.", re.IGNORECASE), "так далее"),
    (re.compile(r"\bи\s+т\.\s*п\.", re.IGNORECASE), "и тому подобное"),
    (re.compile(r"\bт\.\s*п\.", re.IGNORECASE), "тому подобное"),
    (re.compile(r"\bт\.\s*е\.", re.IGNORECASE), "то есть"),
    (re.compile(r"\bи\s+др\.", re.IGNORECASE), "и другие"),
    (re.compile(r"\bи\s+пр\.", re.IGNORECASE), "и прочие"),
    (re.compile(r"\bнапр\.", re.IGNORECASE), "например"),
    (re.compile(r"\bсм\.", re.IGNORECASE), "смотри"),
    (re.compile(r"\bстр\.", re.IGNORECASE), "страница"),
    (re.compile(r"\b(\d{4})\s*г\.(?!\w)", re.IGNORECASE), r"\1 года"),
    (re.compile(r"\b(\d{4}\s*[–—-]\s*\d{4})\s*гг\.(?!\w)", re.IGNORECASE), r"\1 годов"),
)

_ROMAN_VALS = {"I": 1, "V": 5, "X": 10, "L": 50, "C": 100, "D": 500, "M": 1000}
_RU_ROMAN_AFTER_KW_RE = re.compile(
    r"\b(Глава|Часть|Том|Книга|Раздел|Акт|Сцена|Кн\.|Гл\.)\s+([IVXLCDM]{1,7})\b",
    re.IGNORECASE,
)
_RU_ROMAN_CENTURY_RE = re.compile(
    r"\b([IVXLCDM]{1,6})\s*(?:в\.(?!\w)|(?:век[аеу]?|веков)\b)",
)
_RU_ROMAN_CENTURY_RANGE_RE = re.compile(
    r"\b([IVXLCDM]{1,6})\s*[–—-]\s*([IVXLCDM]{1,6})\s*вв\.(?!\w)",
)

_RU_PLUS_VOWEL_RE = re.compile(r"\+([АЕИОУЫЭЮЯаеиоуыэюя])")

_RUACCENT_LOCK = threading.Lock()
_RUACCENT_INSTANCE: Any = None
_RUACCENT_CHECKED = False


def convert_plus_accents_to_combining(text: str) -> str:
    """Convert ``RUAccent`` ``+`` stress marks (``зам+ок``) to Unicode U+0301 (``замо\u0301к``) for Qwen3-TTS / XTTS v2."""
    if not text or "+" not in text:
        return text
    return _RU_PLUS_VOWEL_RE.sub("\\1\u0301", text)


def _roman_to_int(roman: str) -> int | None:
    s = (roman or "").strip().upper()
    if not s or any(ch not in _ROMAN_VALS for ch in s):
        return None
    total = 0
    prev = 0
    for ch in reversed(s):
        val = _ROMAN_VALS[ch]
        if val < prev:
            total -= val
        else:
            total += val
            prev = val
    return total if 1 <= total <= 3999 else None


def _get_ruaccent_instance() -> Any:
    global _RUACCENT_INSTANCE, _RUACCENT_CHECKED
    with _RUACCENT_LOCK:
        if _RUACCENT_CHECKED:
            return _RUACCENT_INSTANCE
        _RUACCENT_CHECKED = True
        try:
            from ruaccent import RUAccent  # type: ignore[import-not-found]

            acc = RUAccent()
            acc.load(omograph_model_size="turbo3.1", use_dictionary=True, tiny_mode=False)
            _RUACCENT_INSTANCE = acc
        except Exception as e:
            logger.debug("RUAccent unavailable (optional): %s", e)
            _RUACCENT_INSTANCE = None
        return _RUACCENT_INSTANCE


def normalize_russian_text_for_tts(text: str, *, apply_ruaccent: bool = False) -> str:
    """Normalize Russian book text for clearer neural TTS pronunciation.

    Cleans typographic noise (soft hyphens, NBSP, asterisk scene breaks), expands
    common Russian abbreviations, converts Roman numerals in chapter/century contexts,
    and optionally runs ``RUAccent`` if installed and requested.
    """
    if not text:
        return ""
    s = text.replace("\r\n", "\n").replace("\u00ad", "").replace("\u00a0", " ")
    # Remove decorative asterisk / tilde scene dividers that TTS reads awkwardly
    s = re.sub(r"(?m)^\s*[*~•·\-–—]{3,}\s*$", "", s)
    s = re.sub(r"(?m)^\s*\*\s+\*\s+\*\s*$", "", s)
    s = re.sub(r"\.{3,}", "…", s)

    # Expand Russian Roman-numeral century ranges & centuries
    def _repl_cent_range(m: re.Match[str]) -> str:
        a = _roman_to_int(m.group(1))
        b = _roman_to_int(m.group(2))
        if a is not None and b is not None:
            return f"{a}–{b} веков"
        return m.group(0)

    def _repl_cent(m: re.Match[str]) -> str:
        val = _roman_to_int(m.group(1))
        if val is None:
            return m.group(0)
        suffix = m.group(0)[len(m.group(1)) :].strip()
        if suffix == "в.":
            return f"{val} века"
        return f"{val} {suffix}"

    def _repl_kw_roman(m: re.Match[str]) -> str:
        val = _roman_to_int(m.group(2))
        if val is None:
            return m.group(0)
        return f"{m.group(1)} {val}"

    s = _RU_ROMAN_CENTURY_RANGE_RE.sub(_repl_cent_range, s)
    s = _RU_ROMAN_CENTURY_RE.sub(_repl_cent, s)
    s = _RU_ROMAN_AFTER_KW_RE.sub(_repl_kw_roman, s)

    for pattern, repl in _RU_ABBREV_RULES:
        s = pattern.sub(repl, s)

    s = re.sub(r"[ \t]{2,}", " ", s)
    s = re.sub(r"\n{3,}", "\n\n", s).strip()

    if apply_ruaccent and s:
        acc = _get_ruaccent_instance()
        if acc is not None:
            try:
                s = str(acc.process_all(s) or s)
            except Exception as e:
                logger.debug("RUAccent processing failed; keeping normalized text: %s", e)
    return s


def make_silence_wav(path: Path, duration_ms: int = 300, sample_rate: int = 24000) -> Path:
    """Create a mono 16-bit PCM silence WAV file using stdlib ``wave``."""
    n_frames = max(1, int(round(sample_rate * (max(1, int(duration_ms)) / 1000.0))))
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(b"\x00\x00" * n_frames)
    return path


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


def split_text_for_tts(text: str, *, max_chars: int = 900) -> list[str]:
    """Split chapter text into sentence-aligned chunks safe for TTS engines."""
    cleaned = re.sub(r"[ \t]+", " ", (text or "").replace("\r\n", "\n")).strip()
    if not cleaned:
        return []
    limit = max(120, int(max_chars))
    chunks: list[str] = []
    current = ""

    for para in cleaned.split("\n"):
        para = para.strip()
        if not para:
            continue
        sentences = _SENTENCE_SPLIT_RE.split(para)
        for sent in sentences:
            sent = sent.strip()
            if not sent:
                continue
            if len(sent) > limit:
                # Hard-wrap overly long sentences on word boundaries
                words = sent.split()
                piece = ""
                for w in words:
                    cand = f"{piece} {w}".strip() if piece else w
                    if len(cand) <= limit:
                        piece = cand
                    else:
                        if current:
                            chunks.append(current)
                            current = ""
                        if piece:
                            chunks.append(piece)
                        piece = w
                if piece:
                    sent = piece
                else:
                    continue

            candidate = f"{current} {sent}".strip() if current else sent
            if len(candidate) <= limit:
                current = candidate
            else:
                if current:
                    chunks.append(current)
                current = sent
        # Preserve paragraph break by flushing if already substantial
        if current and len(current) >= int(limit * 0.65):
            chunks.append(current)
            current = ""

    if current:
        chunks.append(current)
    return chunks


def parse_chapter_selection(spec: str, total_chapters: int) -> list[int]:
    """Parse 1-based chapter selection string like ``'1,3-5'`` into sorted unique indices."""
    raw = (spec or "").strip()
    if not raw:
        return list(range(1, total_chapters + 1))
    chosen: set[int] = set()
    for part in raw.split(","):
        tok = part.strip()
        if not tok:
            continue
        if "-" in tok:
            a_s, b_s = tok.split("-", 1)
            try:
                a, b = int(a_s.strip()), int(b_s.strip())
            except ValueError as e:
                raise TtsError(f"Invalid chapter range: {tok!r}") from e
            if a > b:
                a, b = b, a
            for idx in range(max(1, a), min(total_chapters, b) + 1):
                chosen.add(idx)
        else:
            try:
                idx = int(tok)
            except ValueError as e:
                raise TtsError(f"Invalid chapter index: {tok!r}") from e
            if 1 <= idx <= total_chapters:
                chosen.add(idx)
    return sorted(chosen)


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
                _st, _hdrs, raw = ai_http_bytes(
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
        try:
            info = fetch_ollama_model_info(cfg, eff_model, base_url=url)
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
                    _st, _hdrs, raw = ai_http_bytes(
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

    ffmpeg_bin = find_ffmpeg_binary()
    ffmpeg_note = f"ffmpeg: {ffmpeg_bin}" if ffmpeg_bin else "ffmpeg: NOT FOUND (install ffmpeg for .m4b export)"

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
                status, _hdrs, _raw = ai_http_bytes(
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
        try:
            installed, _note = fetch_ollama_models(cfg, base_url=base_url, speech_only=False)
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
            info = fetch_ollama_model_info(cfg, eff_model, base_url=base_url)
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
                status, _hdrs, _raw = ai_http_bytes(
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
) -> subprocess.CompletedProcess[bytes]:
    if cancel_event is not None and cancel_event.is_set():
        raise AiCancelledError("TTS operation cancelled")
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE if stdin_bytes is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        if stdin_bytes is not None and proc.stdin is not None:
            try:
                proc.stdin.write(stdin_bytes)
                proc.stdin.close()
            except BrokenPipeError:
                pass
        elapsed = 0.0
        step = 0.15
        while proc.poll() is None:
            if cancel_event is not None and cancel_event.is_set():
                proc.terminate()
                try:
                    proc.wait(timeout=3.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
                raise AiCancelledError("TTS operation cancelled")
            if elapsed >= timeout:
                proc.kill()
                raise TtsError(f"Subprocess timed out after {int(timeout)}s: {cmd[0]}")
            if cancel_event is not None:
                cancel_event.wait(step)
            else:
                import time

                time.sleep(step)
            elapsed += step
        out = proc.stdout.read() if proc.stdout else b""
        err = proc.stderr.read() if proc.stderr else b""
        return subprocess.CompletedProcess(cmd, proc.returncode or 0, out, err)
    finally:
        for stream in (proc.stdout, proc.stderr):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass


def _float_setting(cfg: Mapping[str, Any], key: str, default: float, lo: float, hi: float) -> float:
    try:
        val = float(cfg.get(key, default))
    except (TypeError, ValueError):
        val = default
    return max(lo, min(hi, val))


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
            _status, resp_hdrs, body = ai_http_bytes(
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
                _status, resp_hdrs, body = ai_http_bytes(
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
        _status, _resp_hdrs, body = ai_http_bytes(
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
        _status, _resp_hdrs, body = ai_http_bytes(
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
        out_path = out_dir / f"{chunk_stem}.wav"
        cmd = [piper_bin, "--model", eff_model, "--output_file", str(out_path)]
        if abs(eff_speed - 1.0) > 0.02:
            cmd.extend(["--length_scale", f"{1.0 / eff_speed:.2f}"])
        res = _run_subprocess_cancellable(cmd, stdin_bytes=text.encode("utf-8"), cancel_event=cancel_event)
        if res.returncode != 0 or not out_path.is_file():
            err_txt = (res.stderr or b"").decode("utf-8", errors="replace").strip()
            raise TtsError(f"Piper failed (exit {res.returncode}): {err_txt}")
        return out_path

    if eng == "edge_tts":
        out_path = out_dir / f"{chunk_stem}.mp3"
        rate_pct = int(round((eff_speed - 1.0) * 100))
        rate_str = f"{rate_pct:+d}%"
        use_voice = eff_voice or ("ru-RU-DmitryNeural" if (lang or "ru").startswith("ru") else "en-US-AriaNeural")
        edge_bin = _find_binary("edge-tts")
        if edge_bin:
            cmd = [edge_bin, "--voice", use_voice, "--rate", rate_str, "--text", text, "--write-media", str(out_path)]
            res = _run_subprocess_cancellable(cmd, cancel_event=cancel_event)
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
            cmd.extend(["-v", eff_voice])
        if abs(eff_speed - 1.0) > 0.02:
            cmd.extend(["-r", str(int(round(180 * eff_speed)))])
        res = _run_subprocess_cancellable(cmd, stdin_bytes=text.encode("utf-8"), cancel_event=cancel_event)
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
            f"$s.Rate = {rate_val}; "
            + (f"$s.SelectVoice({json.dumps(eff_voice)}); " if eff_voice else "")
            + f"$s.SetOutputToWaveFile({json.dumps(str(out_path))}); "
            + f"$s.Speak([System.IO.File]::ReadAllText({json.dumps(str(txt_file))}, [System.Text.Encoding]::UTF8)); "
            + "$s.Dispose();"
        )
        res = _run_subprocess_cancellable(
            [ps_bin, "-NoProfile", "-NonInteractive", "-Command", ps_script],
            cancel_event=cancel_event,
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
        cmd.extend(["-v", eff_voice])
    if abs(eff_speed - 1.0) > 0.02:
        cmd.extend(["-s", str(int(round(165 * eff_speed)))])
    res = _run_subprocess_cancellable(cmd, stdin_bytes=text.encode("utf-8"), cancel_event=cancel_event)
    if res.returncode != 0 or not out_path.is_file():
        err_txt = (res.stderr or b"").decode("utf-8", errors="replace").strip()
        raise TtsError(f"espeak failed (exit {res.returncode}): {err_txt}")
    return out_path


def measure_audio_duration_ms(audio_path: Path, *, ffprobe_bin: str = "") -> int:
    """Measure audio file duration in milliseconds via stdlib ``wave`` or ``ffprobe``."""
    if audio_path.suffix.lower() == ".wav":
        try:
            with wave.open(str(audio_path), "rb") as wf:
                frames = wf.getnframes()
                rate = wf.getframerate()
                if rate > 0:
                    return max(1, int(round((frames / rate) * 1000)))
        except (wave.Error, OSError) as e:
            logger.debug("WAV duration read failed for %s: %s", audio_path, e)
    probe = ffprobe_bin or find_ffprobe_binary()
    if probe:
        try:
            res = subprocess.run(
                [
                    probe,
                    "-v",
                    "error",
                    "-show_entries",
                    "format=duration",
                    "-of",
                    "default=noprint_wrappers=1:nokey=1",
                    str(audio_path),
                ],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            if res.returncode == 0 and res.stdout.strip():
                sec = float(res.stdout.strip())
                if sec > 0:
                    return max(1, int(round(sec * 1000)))
        except Exception as e:
            logger.debug("ffprobe duration fallback failed for %s: %s", audio_path, e)
    return 1000


def _escape_ffmetadata_val(value: str) -> str:
    txt = str(value or "").replace("\\", "\\\\")
    for ch in ("=", ";", "#"):
        txt = txt.replace(ch, f"\\{ch}")
    return txt.replace("\r\n", " ").replace("\n", " ").strip()


def build_ffmetadata(
    meta: Mapping[str, Any],
    chapters: list[tuple[str, int, int]],
) -> str:
    """Build an ``FFMETADATA1`` text document with book tags and chapter markers."""
    lines = [";FFMETADATA1"]
    title = str(meta.get("title") or "").strip()
    author_parts = [str(meta.get(k) or "").strip() for k in ("first", "mid", "last")]
    artist = " ".join(p for p in author_parts if p)
    album = str(meta.get("series") or title).strip()
    genres = meta.get("genres")
    genre = ", ".join(str(g) for g in genres[:3]) if isinstance(genres, list) and genres else "Audiobook"

    if title:
        lines.append(f"title={_escape_ffmetadata_val(title)}")
    if artist:
        lines.append(f"artist={_escape_ffmetadata_val(artist)}")
        lines.append(f"album_artist={_escape_ffmetadata_val(artist)}")
    if album:
        lines.append(f"album={_escape_ffmetadata_val(album)}")
    if genre:
        lines.append(f"genre={_escape_ffmetadata_val(genre)}")
    lines.append("media_type=2")  # Audiobook in Apple Books / iTunes

    for ch_title, start_ms, end_ms in chapters:
        lines.append("")
        lines.append("[CHAPTER]")
        lines.append("TIMEBASE=1/1000")
        lines.append(f"START={max(0, int(start_ms))}")
        lines.append(f"END={max(int(start_ms) + 1, int(end_ms))}")
        lines.append(f"title={_escape_ffmetadata_val(ch_title)}")

    return "\n".join(lines) + "\n"


def _escape_concat_path(path: Path) -> str:
    return str(path.resolve()).replace("'", "'\\''")


def _build_atempo_filter(speed: float) -> str:
    """Return an ffmpeg ``atempo`` filter for engines without native speed control (e.g. Ollama TTS)."""
    eff = max(0.5, min(2.0, float(speed or 1.0)))
    if abs(eff - 1.0) <= 0.01:
        return ""
    return f"atempo={eff:.3f}"


def _postprocess_chunk_audio(
    chunk_path: Path,
    out_path: Path,
    *,
    ffmpeg_bin: str,
    ffprobe_bin: str = "",
    atempo_speed: float = 1.0,
    apply_micro_fade: bool = False,
    cancel_event: threading.Event | None = None,
) -> Path:
    """Apply per-chunk ffmpeg ``atempo`` and/or gentle 12-15ms micro-fades to eliminate clicks."""
    af_parts: list[str] = []
    atempo = _build_atempo_filter(atempo_speed)
    if atempo:
        af_parts.append(atempo)
    if apply_micro_fade:
        dur_ms = measure_audio_duration_ms(chunk_path, ffprobe_bin=ffprobe_bin)
        eff_dur_s = (dur_ms / 1000.0) / max(0.5, min(2.0, float(atempo_speed or 1.0)))
        af_parts.append("afade=t=in:st=0:d=0.015")
        if eff_dur_s >= 0.06:
            fade_out_st = max(0.0, eff_dur_s - 0.012)
            af_parts.append(f"afade=t=out:st={fade_out_st:.3f}:d=0.012")
    if not af_parts:
        return chunk_path
    cmd = [
        ffmpeg_bin,
        "-y",
        "-i",
        str(chunk_path),
        "-af",
        ",".join(af_parts),
        "-ar",
        "24000",
        "-ac",
        "1",
        "-c:a",
        "pcm_s16le",
        str(out_path),
    ]
    res = _run_subprocess_cancellable(cmd, cancel_event=cancel_event)
    if res.returncode != 0 or not out_path.is_file():
        err_txt = (res.stderr or b"").decode("utf-8", errors="replace").strip()
        raise TtsError(f"ffmpeg chunk post-processing failed: {err_txt}")
    return out_path


def _resolve_audiobook_cover(
    xml_bytes: bytes,
    meta: Mapping[str, Any],
    cfg: Mapping[str, Any],
    *,
    cover_bytes: bytes | None,
    use_cover_studio_if_missing: bool,
    fonts_dir: str | None,
) -> tuple[bytes | None, bool]:
    """Resolve audiobook cover from explicit bytes, FB2 binary, or Cover Studio fallback."""
    eff_cover = cover_bytes
    used_cover_studio = False
    if not eff_cover:
        extracted_cov, _mime = extract_cover_from_fb2(xml_bytes)
        eff_cover = extracted_cov
    if not eff_cover and use_cover_studio_if_missing:
        try:
            from core.cover_studio import CoverMetadata, CoverSpec, render_cover_bytes

            spec = CoverSpec.from_dict(cfg.get("cover_studio_spec"))
            cov_meta = CoverMetadata.from_book_data(meta)
            eff_cover = render_cover_bytes(cov_meta, spec, fonts_dir=fonts_dir)
            used_cover_studio = bool(eff_cover)
        except Exception as e:
            logger.debug("Cover Studio fallback for audiobook failed: %s", e)
    return eff_cover, used_cover_studio


def _prepare_audiobook_scripts_and_cache(
    xml_bytes: bytes,
    selected: list[ChapterChunk],
    *,
    eff_engine: str,
    eff_mode: str,
    eff_speed: float,
    eff_norm_ru: bool,
    eff_ruaccent: bool,
    eff_resume: bool,
    eff_profile: VoiceProfile | None,
    voice: str,
    model: str,
    instruct: str,
    exaggeration: float | None,
    cfg_weight: float | None,
    role_voices: Mapping[str, str] | None,
    role_profiles: Mapping[str, str] | None,
    directed_scripts: Mapping[int, list[Any]] | None,
    resume_dir: str | Path | None,
    cfg: Mapping[str, Any],
) -> tuple[dict[int, list[Any]], Path | None]:
    """Persist/load directed chapter scripts and compute deterministic resume cache directory."""
    from core.ai.tts_director import (
        DirectedSegment,
        get_book_scripts_dir,
        load_directed_script,
        save_directed_script,
    )

    edited_scripts_map: dict[int, list[Any]] = {}
    for k, v in (directed_scripts or {}).items():
        if v:
            edited_scripts_map[int(k)] = [s for s in v if isinstance(s, DirectedSegment) and s.text.strip()]

    scripts_dir = get_book_scripts_dir(resume_dir, xml_bytes) if (eff_mode == "professional" and resume_dir) else None
    if scripts_dir is not None:
        for ch_idx, segs in edited_scripts_map.items():
            if segs:
                try:
                    save_directed_script(scripts_dir / f"chapter_{ch_idx:04d}_script.json", segs)
                except Exception as e:
                    logger.debug("Failed to persist TTS script for chapter %d: %s", ch_idx, e)
        if eff_resume and scripts_dir.is_dir():
            for ch in selected:
                if ch.index not in edited_scripts_map:
                    loaded = load_directed_script(scripts_dir / f"chapter_{ch.index:04d}_script.json")
                    if loaded:
                        edited_scripts_map[ch.index] = loaded

    scripts_digest = ""
    if edited_scripts_map:
        scripts_digest = hashlib.sha256(
            json.dumps(
                {str(k): [s.to_dict() for s in v] for k, v in sorted(edited_scripts_map.items())},
                ensure_ascii=False,
                sort_keys=True,
            ).encode("utf-8")
        ).hexdigest()[:16]

    cache_job_dir: Path | None = None
    if eff_resume and resume_dir:
        fp_payload = json.dumps(
            {
                "book": hashlib.sha256(xml_bytes).hexdigest()[:24],
                "engine": eff_engine,
                "mode": eff_mode,
                "voice": (voice or str(cfg.get("ai_tts_voice") or "")).strip(),
                "model": (model or str(cfg.get("ai_tts_model") or "")).strip(),
                "speed": round(eff_speed, 2),
                "profile": eff_profile.slug if eff_profile else "",
                "instruct": (instruct or str(cfg.get("ai_tts_instruct") or "")).strip(),
                "exag": exaggeration if exaggeration is not None else str(cfg.get("ai_tts_exaggeration", "0.5")),
                "cfg_w": cfg_weight if cfg_weight is not None else str(cfg.get("ai_tts_cfg_weight", "0.5")),
                "norm_ru": eff_norm_ru,
                "ruaccent": eff_ruaccent,
                "role_voices": dict(role_voices or {}),
                "role_profiles": dict(role_profiles or {}),
                "scripts_digest": scripts_digest,
            },
            sort_keys=True,
        )
        job_key = hashlib.sha256(fp_payload.encode("utf-8")).hexdigest()[:16]
        cache_job_dir = Path(resume_dir) / job_key
        cache_job_dir.mkdir(parents=True, exist_ok=True)

    return edited_scripts_map, cache_job_dir


def _merge_chapter_wav(
    chunk_entries: list[tuple[Path, int]],
    ch_wav: Path,
    *,
    tmp_dir: Path,
    idx: int,
    ffmpeg_bin: str,
    eff_engine: str,
    eff_mode: str,
    eff_speed: float,
    get_silence_wav: Callable[[int], Path | None],
    cancel_event: threading.Event | None,
) -> Path:
    """Concatenate synthesized chapter chunks with inter-chunk pauses into a normalized WAV."""
    atempo_filter = (
        _build_atempo_filter(eff_speed)
        if (eff_engine == "ollama_tts" and eff_mode != "professional")
        else ""
    )
    if (
        len(chunk_entries) == 1
        and chunk_entries[0][0].suffix.lower() == ".wav"
        and eff_engine != "ollama_tts"
        and not atempo_filter
    ):
        return chunk_entries[0][0]

    ch_concat = tmp_dir / f"chapter_{idx:04d}_concat.txt"
    concat_lines: list[str] = []
    for p_i, (p, pause_ms) in enumerate(chunk_entries):
        concat_lines.append(f"file '{_escape_concat_path(p)}'\n")
        if p_i < len(chunk_entries) - 1:
            p_wav = get_silence_wav(pause_ms)
            if p_wav is not None:
                concat_lines.append(f"file '{_escape_concat_path(p_wav)}'\n")
    ch_concat.write_text("".join(concat_lines), encoding="utf-8")
    merge_cmd = [
        ffmpeg_bin,
        "-y",
        "-f",
        "concat",
        "-safe",
        "0",
        "-i",
        str(ch_concat),
    ]
    af_parts: list[str] = []
    if atempo_filter:
        af_parts.append(atempo_filter)
    if eff_mode == "professional":
        af_parts.append("afade=t=in:st=0:d=0.015")
    if af_parts:
        merge_cmd.extend(["-af", ",".join(af_parts)])
    merge_cmd.extend([
        "-ar",
        "24000",
        "-ac",
        "1",
        "-c:a",
        "pcm_s16le",
        str(ch_wav),
    ])
    res = _run_subprocess_cancellable(merge_cmd, cancel_event=cancel_event)
    if res.returncode != 0 or not ch_wav.is_file():
        err_txt = (res.stderr or b"").decode("utf-8", errors="replace").strip()
        raise TtsError(f"ffmpeg chapter merge failed: {err_txt}")
    return ch_wav


def _mux_audiobook_m4b(
    chapter_wavs: list[tuple[ChapterChunk, Path, int]],
    meta: Mapping[str, Any],
    dest: Path,
    *,
    tmp_dir: Path,
    ffmpeg_bin: str,
    eff_bitrate: str,
    eff_loudnorm: bool,
    eff_cover: bytes | None,
    cancel_event: threading.Event | None,
) -> tuple[list[AudiobookChapter], int]:
    """Mux chapter WAVs, FFMETADATA1 chapter markers, and optional cover art into ``dest``."""
    book_concat = tmp_dir / "book_concat.txt"
    book_concat.write_text(
        "".join(f"file '{_escape_concat_path(w)}'\n" for _, w, _ in chapter_wavs),
        encoding="utf-8",
    )

    cursor_ms = 0
    ab_chapters: list[AudiobookChapter] = []
    ff_ch_tuples: list[tuple[str, int, int]] = []
    for ch, _wav, dur_ms in chapter_wavs:
        start_ms = cursor_ms
        end_ms = cursor_ms + max(1, dur_ms)
        cursor_ms = end_ms
        ab_chapters.append(AudiobookChapter(index=ch.index, title=ch.title, start_ms=start_ms, end_ms=end_ms))
        ff_ch_tuples.append((ch.title, start_ms, end_ms))

    meta_path = tmp_dir / "ffmetadata.txt"
    meta_path.write_text(build_ffmetadata(meta, ff_ch_tuples), encoding="utf-8")

    cover_path: Path | None = None
    if eff_cover:
        cover_path = tmp_dir / "cover.jpg"
        cover_path.write_bytes(eff_cover)

    fd, tmp_out_name = tempfile.mkstemp(prefix=".fbc_m4b_", suffix=".m4b", dir=str(dest.parent))
    os.close(fd)
    tmp_out = Path(tmp_out_name)

    def _build_mux_cmd(with_loudnorm: bool) -> list[str]:
        cmd = [
            ffmpeg_bin,
            "-y",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(book_concat),
            "-i",
            str(meta_path),
        ]
        if cover_path is not None:
            cmd.extend(["-i", str(cover_path)])
        cmd.extend(["-map", "0:a"])
        if cover_path is not None:
            cmd.extend(["-map", "2:v", "-c:v", "copy", "-disposition:v:0", "attached_pic"])
        if with_loudnorm:
            cmd.extend(["-af", "loudnorm=I=-16:TP=-1.5:LRA=11"])
        cmd.extend([
            "-map_metadata",
            "1",
            "-map_chapters",
            "1",
            "-c:a",
            "aac",
            "-b:a",
            eff_bitrate,
            "-movflags",
            "+faststart",
            "-f",
            "ipod",
            str(tmp_out),
        ])
        return cmd

    try:
        res = _run_subprocess_cancellable(_build_mux_cmd(eff_loudnorm), cancel_event=cancel_event, timeout=600.0)
        if (res.returncode != 0 or not tmp_out.is_file()) and eff_loudnorm:
            logger.warning("ffmpeg loudnorm failed (exit %s); retrying without loudnorm", res.returncode)
            res = _run_subprocess_cancellable(_build_mux_cmd(False), cancel_event=cancel_event, timeout=600.0)
        if res.returncode != 0 or not tmp_out.is_file():
            err_txt = (res.stderr or b"").decode("utf-8", errors="replace").strip()
            raise TtsError(f"ffmpeg M4B muxing failed (exit {res.returncode}): {err_txt}")
        atomic_replace(tmp_out, dest)
    except Exception:
        try:
            if tmp_out.exists():
                tmp_out.unlink()
        except OSError:
            pass
        raise

    return ab_chapters, cursor_ms


def export_book_to_m4b(
    xml_bytes: bytes,
    output_path: str | Path,
    app_settings: Mapping[str, Any] | None = None,
    *,
    engine: str = "",
    voice: str = "",
    model: str = "",
    speed: float | None = None,
    bitrate: str = "",
    chapter_indices: list[int] | None = None,
    cover_bytes: bytes | None = None,
    use_cover_studio_if_missing: bool = True,
    fonts_dir: str | None = None,
    normalize_ru: bool | None = None,
    use_ruaccent: bool | None = None,
    loudnorm: bool | None = None,
    paragraph_pause_ms: int = 300,
    voice_profile: VoiceProfile | None = None,
    voices_dir: str | Path | None = None,
    instruct: str = "",
    exaggeration: float | None = None,
    cfg_weight: float | None = None,
    mode: str = "",
    role_voices: Mapping[str, str] | None = None,
    role_profiles: Mapping[str, str] | None = None,
    directed_scripts: Mapping[int, list[Any]] | None = None,
    cache_path: str | Path | None = None,
    resume_dir: str | Path | None = None,
    resume: bool | None = None,
    progress_callback: Callable[[int, int, str], None] | None = None,
    detail_progress_callback: Callable[[AudiobookProgress], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> AudiobookResult:
    """Convert an FB2 book into a chaptered ``.m4b`` audiobook with cover art."""
    ffmpeg_bin = find_ffmpeg_binary()
    if not ffmpeg_bin:
        raise TtsError("ffmpeg not found in PATH. Install ffmpeg (e.g. 'brew install ffmpeg' or 'winget install Gyan.FFmpeg').")
    ffprobe_bin = find_ffprobe_binary()

    cfg = dict(app_settings or {})
    eff_engine = (engine or str(cfg.get("ai_tts_engine") or "kokoro")).strip().lower()
    if eff_engine not in TTS_ENGINES:
        raise TtsError(f"Unsupported TTS engine: {eff_engine}")
    eff_mode = (mode or str(cfg.get("ai_tts_mode") or "standard")).strip().lower()
    if eff_mode not in TTS_MODES:
        eff_mode = "standard"
    eff_bitrate = (bitrate or str(cfg.get("ai_tts_bitrate") or "64k")).strip()
    if eff_bitrate not in TTS_BITRATES:
        eff_bitrate = "64k"
    if speed is None:
        try:
            eff_speed = float(cfg.get("ai_tts_speed") or 1.0)
        except (TypeError, ValueError):
            eff_speed = 1.0
    else:
        eff_speed = float(speed)

    eff_norm_ru = _is_setting_true(cfg, "ai_tts_normalize_ru", True) if normalize_ru is None else bool(normalize_ru)
    eff_ruaccent = _is_setting_true(cfg, "ai_tts_ruaccent", False) if use_ruaccent is None else bool(use_ruaccent)
    eff_loudnorm = _is_setting_true(cfg, "ai_tts_loudnorm", True) if loudnorm is None else bool(loudnorm)
    eff_resume = _is_setting_true(cfg, "ai_tts_resume_enabled", True) if resume is None else bool(resume)
    eff_max_chars = DEFAULT_TTS_CHUNK_CHARS.get(eff_engine, 900)

    eff_profile = voice_profile
    if eff_profile is None and voices_dir:
        prof_slug = str(cfg.get("ai_tts_voice_profile") or "").strip()
        if prof_slug:
            eff_profile = load_voice_profile(voices_dir, prof_slug)

    meta = parse_metadata(xml_bytes)
    _title, book_lang, all_chapters = extract_fb2_chapters(xml_bytes)
    if not all_chapters:
        raise TtsError("Book contains no readable chapters")

    if chapter_indices:
        wanted = set(chapter_indices)
        selected: list[ChapterChunk] = [c for c in all_chapters if c.index in wanted]
    else:
        selected = list(all_chapters)
    if not selected:
        raise TtsError("No chapters selected for narration")

    eff_cover, used_cover_studio = _resolve_audiobook_cover(
        xml_bytes,
        meta,
        cfg,
        cover_bytes=cover_bytes,
        use_cover_studio_if_missing=use_cover_studio_if_missing,
        fonts_dir=fonts_dir,
    )

    dest = Path(output_path)
    if dest.suffix.lower() != ".m4b":
        dest = dest.with_suffix(".m4b")
    dest.parent.mkdir(parents=True, exist_ok=True)

    from core.ai.tts_director import (
        DirectedSegment,
        extract_fb2_chapter_blocks,
        extract_text_blocks_from_chapter,
        load_cached_xray_characters,
        prepare_directed_chapter_segments,
        recompute_segment_prosody,
    )

    edited_scripts_map, cache_job_dir = _prepare_audiobook_scripts_and_cache(
        xml_bytes,
        selected,
        eff_engine=eff_engine,
        eff_mode=eff_mode,
        eff_speed=eff_speed,
        eff_norm_ru=eff_norm_ru,
        eff_ruaccent=eff_ruaccent,
        eff_resume=eff_resume,
        eff_profile=eff_profile,
        voice=voice,
        model=model,
        instruct=instruct,
        exaggeration=exaggeration,
        cfg_weight=cfg_weight,
        role_voices=role_voices,
        role_profiles=role_profiles,
        directed_scripts=directed_scripts,
        resume_dir=resume_dir,
        cfg=cfg,
    )

    is_ru = (book_lang or "ru").lower().startswith("ru")
    total_ch = len(selected)
    resumed_chapters = 0
    started_at = time.monotonic()
    done_chunks = 0
    done_synth_chars = 0
    synth_time_sec = 0.0
    total_chunks = 0
    total_synth_chars = 0

    def _emit_detail(
        stage: str,
        ch_idx: int,
        ch_title: str,
        chunk_idx: int,
        ch_chunks: int,
    ) -> None:
        if detail_progress_callback is None:
            return
        elapsed = max(0.0, time.monotonic() - started_at)
        if stage == "analyzing":
            pct = min(15.0, max(1.0, (ch_idx / max(1, total_ch)) * 15.0))
            eta: float | None = None
        elif stage == "muxing":
            pct = 97.0
            eta = None
        elif stage == "done":
            pct = 100.0
            eta = 0.0
        else:
            base_pct = 15.0 if eff_mode == "professional" else 0.0
            span_pct = 96.0 - base_pct
            ratio = (done_chunks / total_chunks) if total_chunks > 0 else (ch_idx / max(1, total_ch))
            pct = min(96.0, max(base_pct, base_pct + ratio * span_pct))
            if done_synth_chars > 0 and synth_time_sec > 0.05 and total_synth_chars > done_synth_chars:
                eta = (total_synth_chars - done_synth_chars) * (synth_time_sec / done_synth_chars)
            elif total_synth_chars > 0 and done_synth_chars >= total_synth_chars:
                eta = 0.0
            else:
                eta = None
        detail_progress_callback(
            AudiobookProgress(
                stage=stage,
                chapter_index=ch_idx,
                chapters_total=total_ch,
                chapter_title=ch_title,
                chunk_index=chunk_idx,
                chapter_chunks=ch_chunks,
                chunks_done=done_chunks,
                chunks_total=total_chunks,
                percent=pct,
                elapsed_sec=elapsed,
                eta_sec=eta,
            )
        )

    fb2_blocks_map = extract_fb2_chapter_blocks(xml_bytes) if eff_mode == "professional" else {}
    known_characters = (
        load_cached_xray_characters(cache_path, xml_bytes=xml_bytes, book_title=str(meta.get("title") or _title))
        if eff_mode == "professional"
        else []
    )
    base_instruct = (instruct or str(cfg.get("ai_tts_instruct") or "")).strip()
    eff_role_voices = {
        "male": str((role_voices or {}).get("male") or cfg.get("ai_tts_role_male_voice") or "").strip(),
        "female": str((role_voices or {}).get("female") or cfg.get("ai_tts_role_female_voice") or "").strip(),
    }
    eff_role_profiles = {
        "male": str((role_profiles or {}).get("male") or cfg.get("ai_tts_role_male_profile") or "").strip(),
        "female": str((role_profiles or {}).get("female") or cfg.get("ai_tts_role_female_profile") or "").strip(),
    }

    # Pre-plan chapter segments so progress bar & ETA know the exact workload up front.
    planned: list[tuple[ChapterChunk, Path | None, list[DirectedSegment], bool]] = []
    for ch_pos, ch in enumerate(selected, start=1):
        if cancel_event is not None and cancel_event.is_set():
            raise AiCancelledError("Audiobook export cancelled")
        cached_ch_wav = (cache_job_dir / f"chapter_{ch.index:04d}.wav") if cache_job_dir is not None else None
        if cached_ch_wav is not None and cached_ch_wav.is_file() and cached_ch_wav.stat().st_size > 44:
            planned.append((ch, cached_ch_wav, [], True))
            continue
        if eff_mode == "professional":
            if ch.index in edited_scripts_map and edited_scripts_map[ch.index]:
                ch_segments = [
                    recompute_segment_prosody(
                        s,
                        engine=eff_engine,
                        is_ru=is_ru,
                        base_instruct=base_instruct,
                        role_voices=eff_role_voices,
                        role_profiles=eff_role_profiles,
                    )
                    for s in edited_scripts_map[ch.index]
                    if isinstance(s, DirectedSegment) and s.text.strip()
                ]
            else:
                _emit_detail("analyzing", ch_pos, ch.title, 0, 0)
                blocks = fb2_blocks_map.get(ch.index) or extract_text_blocks_from_chapter(ch.title, ch.text)
                ch_segments = prepare_directed_chapter_segments(
                    blocks,
                    engine=eff_engine,
                    app_settings=cfg,
                    lang=book_lang or "ru",
                    normalize_ru=eff_norm_ru,
                    use_ruaccent=eff_ruaccent,
                    use_llm=True,
                    base_instruct=base_instruct,
                    role_voices=eff_role_voices,
                    role_profiles=eff_role_profiles,
                    known_characters=known_characters,
                    cache_path=cache_path,
                    cancel_event=cancel_event,
                )
            planned.append((ch, cached_ch_wav, ch_segments, False))
        else:
            narration_text = f"{ch.title}.\n{ch.text}" if ch.title else ch.text
            if is_ru and eff_norm_ru:
                narration_text = normalize_russian_text_for_tts(narration_text, apply_ruaccent=False)
            ch_chunks = split_text_for_tts(narration_text, max_chars=eff_max_chars)
            ch_segments = [
                DirectedSegment(text=c, pause_after_ms=max(0, int(paragraph_pause_ms))) for c in ch_chunks
            ]
            planned.append((ch, cached_ch_wav, ch_segments, False))

    total_chunks = sum(len(segs) for _, _, segs, is_cached in planned if not is_cached)
    total_synth_chars = sum(sum(len(s.text) for s in segs) for _, _, segs, is_cached in planned if not is_cached)

    with tempfile.TemporaryDirectory(prefix="fbc_tts_") as tmp_str:
        tmp_dir = Path(tmp_str)
        silence_cache: dict[int, Path] = {}

        def _get_silence_wav(dur_ms: int) -> Path | None:
            ms = int(dur_ms)
            if ms <= 0:
                return None
            if ms not in silence_cache:
                silence_cache[ms] = make_silence_wav(tmp_dir / f"pause_{ms}.wav", duration_ms=ms, sample_rate=24000)
            return silence_cache[ms]

        loaded_profiles_cache: dict[str, VoiceProfile | None] = {}

        def _resolve_seg_profile(slug: str) -> VoiceProfile | None:
            clean_slug = str(slug or "").strip()
            if not clean_slug or not voices_dir:
                return eff_profile
            if clean_slug not in loaded_profiles_cache:
                loaded_profiles_cache[clean_slug] = load_voice_profile(voices_dir, clean_slug)
            return loaded_profiles_cache[clean_slug] or eff_profile

        chapter_wavs: list[tuple[ChapterChunk, Path, int]] = []

        for idx, (ch, cached_ch_wav, segments, is_cached) in enumerate(planned, start=1):
            if cancel_event is not None and cancel_event.is_set():
                raise AiCancelledError("Audiobook export cancelled")
            if progress_callback is not None:
                progress_callback(idx, total_ch, ch.title)

            if is_cached and cached_ch_wav is not None:
                dur_ms = measure_audio_duration_ms(cached_ch_wav, ffprobe_bin=ffprobe_bin)
                chapter_wavs.append((ch, cached_ch_wav, dur_ms))
                resumed_chapters += 1
                _emit_detail("cached", idx, ch.title, 0, 0)
                continue

            if not segments:
                continue

            _emit_detail("synthesizing", idx, ch.title, 0, len(segments))

            chunk_entries: list[tuple[Path, int]] = []
            for c_idx, seg in enumerate(segments, start=1):
                if cancel_event is not None and cancel_event.is_set():
                    raise AiCancelledError("Audiobook export cancelled")
                chunk_txt = seg.text
                if eff_mode != "professional" and is_ru and eff_norm_ru and eff_ruaccent:
                    acc = _get_ruaccent_instance()
                    if acc is not None:
                        try:
                            chunk_txt = str(acc.process_all(chunk_txt) or chunk_txt)
                        except Exception as e:
                            logger.debug("RUAccent chunk processing failed: %s", e)
                        if eff_engine in ("qwen3_tts", "xtts_v2"):
                            chunk_txt = convert_plus_accents_to_combining(chunk_txt)
                seg_speed = max(0.5, min(2.0, eff_speed * float(seg.speed_factor or 1.0)))
                seg_instruct = seg.instruct if (eff_mode == "professional" and seg.instruct) else instruct
                seg_exag = seg.exaggeration if (eff_mode == "professional" and seg.exaggeration is not None) else exaggeration
                seg_cfg_w = seg.cfg_weight if (eff_mode == "professional" and seg.cfg_weight is not None) else cfg_weight
                seg_voice = seg.voice_override if (eff_mode == "professional" and seg.voice_override) else voice
                seg_profile = _resolve_seg_profile(seg.profile_slug) if (eff_mode == "professional" and seg.profile_slug) else eff_profile
                t0 = time.monotonic()
                cf = synthesize_text_chunk(
                    chunk_txt,
                    tmp_dir,
                    f"ch{idx:04d}_part{c_idx:04d}",
                    engine=eff_engine,
                    app_settings=cfg,
                    voice=seg_voice,
                    model=model,
                    speed=seg_speed,
                    lang=book_lang or "ru",
                    voice_profile=seg_profile,
                    voices_dir=voices_dir,
                    instruct=seg_instruct,
                    exaggeration=seg_exag,
                    cfg_weight=seg_cfg_w,
                    use_ruaccent=eff_ruaccent,
                    cancel_event=cancel_event,
                )
                synth_time_sec += max(0.0, time.monotonic() - t0)
                if eff_mode == "professional":
                    chunk_atempo = seg_speed if (eff_engine == "ollama_tts" and abs(seg_speed - 1.0) > 0.01) else 1.0
                    cf = _postprocess_chunk_audio(
                        cf,
                        tmp_dir / f"ch{idx:04d}_part{c_idx:04d}_pp.wav",
                        ffmpeg_bin=ffmpeg_bin,
                        ffprobe_bin=ffprobe_bin,
                        atempo_speed=chunk_atempo,
                        apply_micro_fade=True,
                        cancel_event=cancel_event,
                    )
                chunk_entries.append((cf, seg.pause_after_ms))
                done_chunks += 1
                done_synth_chars += len(seg.text)
                _emit_detail("synthesizing", idx, ch.title, c_idx, len(segments))

            ch_wav = _merge_chapter_wav(
                chunk_entries,
                tmp_dir / f"chapter_{idx:04d}.wav",
                tmp_dir=tmp_dir,
                idx=idx,
                ffmpeg_bin=ffmpeg_bin,
                eff_engine=eff_engine,
                eff_mode=eff_mode,
                eff_speed=eff_speed,
                get_silence_wav=_get_silence_wav,
                cancel_event=cancel_event,
            )

            if cached_ch_wav is not None:
                tmp_cache = cached_ch_wav.with_suffix(".tmp.wav")
                shutil.copy2(ch_wav, tmp_cache)
                atomic_replace(tmp_cache, cached_ch_wav)
                ch_wav = cached_ch_wav

            dur_ms = measure_audio_duration_ms(ch_wav, ffprobe_bin=ffprobe_bin)
            chapter_wavs.append((ch, ch_wav, dur_ms))

        if not chapter_wavs:
            raise TtsError("No audio segments were produced")

        _emit_detail("muxing", total_ch, selected[-1].title, 0, 0)
        ab_chapters, cursor_ms = _mux_audiobook_m4b(
            chapter_wavs,
            meta,
            dest,
            tmp_dir=tmp_dir,
            ffmpeg_bin=ffmpeg_bin,
            eff_bitrate=eff_bitrate,
            eff_loudnorm=eff_loudnorm,
            eff_cover=eff_cover,
            cancel_event=cancel_event,
        )

    if cache_job_dir is not None and cache_job_dir.exists():
        shutil.rmtree(cache_job_dir, ignore_errors=True)

    _emit_detail("done", total_ch, selected[-1].title, 0, 0)

    return AudiobookResult(
        output_path=dest,
        engine=eff_engine,
        chapters=ab_chapters,
        total_duration_ms=cursor_ms,
        has_cover=bool(eff_cover),
        used_cover_studio=used_cover_studio,
        resumed_chapters=resumed_chapters,
    )
