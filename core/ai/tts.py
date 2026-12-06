"""Local TTS -> M4B audiobook exporter for FBC GUI (Module 10).

Pure-Python headless module (zero PyQt6 imports) supporting optional neural/local TTS
backends (Kokoro-FastAPI / OpenAI-compatible, Piper CLI, Silero HTTP API, Edge-TTS,
and built-in OS System TTS) and chaptered ``.m4b`` assembly via ``ffmpeg`` with
embedded cover art (including automatic Cover Studio fallback).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import wave
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from core.ai.client import ENV_LLM_API_KEY, resolve_ai_secret
from core.ai.http import AiCancelledError, AiHttpError, ai_http_bytes
from core.ai.xray import ChapterChunk, extract_fb2_chapters
from core.fb2_processor import extract_cover_from_fb2, parse_metadata
from core.logger import get_logger

logger = get_logger("ai_tts")

__all__ = [
    "AudiobookChapter",
    "AudiobookResult",
    "DEFAULT_TTS_URLS",
    "DEFAULT_TTS_VOICES",
    "TTS_BITRATES",
    "TTS_ENGINES",
    "TtsError",
    "build_ffmetadata",
    "export_book_to_m4b",
    "find_ffmpeg_binary",
    "find_ffprobe_binary",
    "measure_audio_duration_ms",
    "parse_chapter_selection",
    "split_text_for_tts",
    "synthesize_text_chunk",
    "test_tts_connection",
]

TTS_ENGINES = ("kokoro", "piper", "silero", "edge_tts", "system")

DEFAULT_TTS_URLS: dict[str, str] = {
    "kokoro": "http://localhost:8880",
    "silero": "http://localhost:8010",
    "piper": "",
    "edge_tts": "",
    "system": "",
}

DEFAULT_TTS_VOICES: dict[str, str] = {
    "kokoro": "af_heart",
    "silero": "aidar",
    "edge_tts": "ru-RU-DmitryNeural",
    "piper": "",
    "system": "",
}

TTS_BITRATES = ("48k", "64k", "96k", "128k")

_EXTRA_BIN_DIRS = (
    "/opt/homebrew/bin",
    "/usr/local/bin",
    "/usr/bin",
)

_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?…])\s+")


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
class AudiobookResult:
    """Result summary of an M4B audiobook export."""

    output_path: Path
    engine: str
    chapters: list[AudiobookChapter]
    total_duration_ms: int
    has_cover: bool
    used_cover_studio: bool = False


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
    return str((app_settings or {}).get("ai_allow_local_endpoints", "true")).strip().lower() == "true"


def test_tts_connection(app_settings: Mapping[str, Any] | None = None) -> tuple[bool, str]:
    """Verify configured TTS engine and ``ffmpeg`` availability."""
    cfg = dict(app_settings or {})
    engine = str(cfg.get("ai_tts_engine") or "kokoro").strip().lower()
    if engine not in TTS_ENGINES:
        return False, f"Unknown TTS engine: {engine}"

    ffmpeg_bin = find_ffmpeg_binary()
    ffmpeg_note = f"ffmpeg: {ffmpeg_bin}" if ffmpeg_bin else "ffmpeg: NOT FOUND (install ffmpeg for .m4b export)"

    if engine == "kokoro":
        base_url = str(cfg.get("ai_tts_base_url") or DEFAULT_TTS_URLS["kokoro"]).strip().rstrip("/")
        if not base_url:
            return False, "Kokoro / OpenAI-compatible TTS base URL is empty"
        headers: dict[str, str] = {}
        api_key = resolve_ai_secret(cfg, "ai_llm_api_key", ENV_LLM_API_KEY)
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        for probe_path in ("/v1/audio/voices", "/v1/models", "/health"):
            try:
                status, _hdrs, _raw = ai_http_bytes(
                    f"{base_url}{probe_path}",
                    method="GET",
                    headers=headers,
                    timeout=8.0,
                    allow_local=_allow_local(cfg),
                )
                return bool(ffmpeg_bin), f"Kokoro TTS OK ({status}) · {ffmpeg_note}"
            except AiHttpError:
                continue
        return False, f"Kokoro TTS server unreachable at {base_url} · {ffmpeg_note}"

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
        except Exception:
            pass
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
    eff_model = (model or str(cfg.get("ai_tts_model") or "")).strip()
    eff_speed = max(0.5, min(2.0, float(speed or 1.0)))

    if eng == "kokoro":
        base_url = str(cfg.get("ai_tts_base_url") or DEFAULT_TTS_URLS["kokoro"]).strip().rstrip("/")
        if not base_url:
            raise TtsError("Kokoro TTS base URL is not configured")
        headers: dict[str, str] = {}
        api_key = resolve_ai_secret(cfg, "ai_llm_api_key", ENV_LLM_API_KEY)
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        payload = {
            "model": eff_model or "kokoro",
            "input": text,
            "voice": eff_voice or "af_heart",
            "speed": eff_speed,
            "response_format": "wav",
        }
        headers["Content-Type"] = "application/json; charset=utf-8"
        _status, resp_hdrs, body = ai_http_bytes(
            f"{base_url}/v1/audio/speech",
            method="POST",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers=headers,
            timeout=120.0,
            allow_local=_allow_local(cfg),
            max_bytes=64 * 1024 * 1024,
            cancel_event=cancel_event,
        )
        ctype = str(resp_hdrs.get("content-type") or "").lower()
        ext = ".mp3" if "mpeg" in ctype else ".wav"
        out_path = out_dir / f"{chunk_stem}{ext}"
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
        except Exception:
            pass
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
    progress_callback: Callable[[int, int, str], None] | None = None,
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

    dest = Path(output_path)
    if dest.suffix.lower() != ".m4b":
        dest = dest.with_suffix(".m4b")
    dest.parent.mkdir(parents=True, exist_ok=True)

    total_ch = len(selected)
    with tempfile.TemporaryDirectory(prefix="fbc_tts_") as tmp_str:
        tmp_dir = Path(tmp_str)
        chapter_wavs: list[tuple[ChapterChunk, Path, int]] = []

        for idx, ch in enumerate(selected, start=1):
            if cancel_event is not None and cancel_event.is_set():
                raise AiCancelledError("Audiobook export cancelled")
            if progress_callback is not None:
                progress_callback(idx, total_ch, ch.title)

            narration_text = f"{ch.title}.\n{ch.text}" if ch.title else ch.text
            chunks = split_text_for_tts(narration_text)
            if not chunks:
                continue

            chunk_files: list[Path] = []
            for c_idx, chunk_txt in enumerate(chunks, start=1):
                cf = synthesize_text_chunk(
                    chunk_txt,
                    tmp_dir,
                    f"ch{idx:04d}_part{c_idx:04d}",
                    engine=eff_engine,
                    app_settings=cfg,
                    voice=voice,
                    model=model,
                    speed=eff_speed,
                    lang=book_lang or "ru",
                    cancel_event=cancel_event,
                )
                chunk_files.append(cf)

            ch_wav = tmp_dir / f"chapter_{idx:04d}.wav"
            if len(chunk_files) == 1 and chunk_files[0].suffix.lower() == ".wav":
                ch_wav = chunk_files[0]
            else:
                ch_concat = tmp_dir / f"chapter_{idx:04d}_concat.txt"
                ch_concat.write_text(
                    "".join(f"file '{_escape_concat_path(p)}'\n" for p in chunk_files),
                    encoding="utf-8",
                )
                res = _run_subprocess_cancellable(
                    [
                        ffmpeg_bin,
                        "-y",
                        "-f",
                        "concat",
                        "-safe",
                        "0",
                        "-i",
                        str(ch_concat),
                        "-ar",
                        "24000",
                        "-ac",
                        "1",
                        "-c:a",
                        "pcm_s16le",
                        str(ch_wav),
                    ],
                    cancel_event=cancel_event,
                )
                if res.returncode != 0 or not ch_wav.is_file():
                    err_txt = (res.stderr or b"").decode("utf-8", errors="replace").strip()
                    raise TtsError(f"ffmpeg chapter merge failed: {err_txt}")

            dur_ms = measure_audio_duration_ms(ch_wav, ffprobe_bin=ffprobe_bin)
            chapter_wavs.append((ch, ch_wav, dur_ms))

        if not chapter_wavs:
            raise TtsError("No audio segments were produced")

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
        try:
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
            res = _run_subprocess_cancellable(cmd, cancel_event=cancel_event, timeout=600.0)
            if res.returncode != 0 or not tmp_out.is_file():
                err_txt = (res.stderr or b"").decode("utf-8", errors="replace").strip()
                raise TtsError(f"ffmpeg M4B muxing failed (exit {res.returncode}): {err_txt}")
            os.replace(tmp_out, dest)
        except Exception:
            try:
                if tmp_out.exists():
                    tmp_out.unlink()
            except OSError:
                pass
            raise

    return AudiobookResult(
        output_path=dest,
        engine=eff_engine,
        chapters=ab_chapters,
        total_duration_ms=cursor_ms,
        has_cover=bool(eff_cover),
        used_cover_studio=used_cover_studio,
    )
