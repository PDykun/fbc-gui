"""Local reference voice profile storage for neural TTS voice cloning (Stage 2).

Pure-Python headless module (zero PyQt6 imports) that stores clean 24 kHz mono WAV
reference clips alongside their exact ``ref_text`` transcript and metadata JSON.
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import wave
from dataclasses import dataclass
from pathlib import Path

from core.fs_utils import atomic_replace, ensure_within_dir
from core.logger import get_logger

logger = get_logger("ai_tts_voices")

__all__ = [
    "SUPPORTED_VOICE_AUDIO_EXTS",
    "VoiceProfile",
    "VoiceProfileError",
    "delete_voice_profile",
    "encode_profile_wav_base64",
    "get_voice_profiles_dir",
    "list_voice_profiles",
    "load_voice_profile",
    "save_voice_profile",
    "slugify_voice_name",
    "update_voice_profile_meta",
]

SUPPORTED_VOICE_AUDIO_EXTS = (".wav", ".mp3", ".m4a", ".ogg", ".flac", ".aiff", ".aac")

_SLUG_RE = re.compile(r"[^a-zA-Z0-9_\-а-яА-ЯёЁ]+")


class VoiceProfileError(RuntimeError):
    """Raised when creating, updating, or loading a voice profile fails."""


@dataclass(frozen=True)
class VoiceProfile:
    """Stored reference voice profile for zero-shot TTS cloning."""

    slug: str
    name: str
    wav_path: Path
    ref_text: str = ""
    lang: str = "ru"
    duration_ms: int = 0


def get_voice_profiles_dir(base_dir: str | Path) -> Path:
    """Return the directory where local voice cloning profiles are stored."""
    return Path(base_dir) / "tts_voices" / "clones"


def slugify_voice_name(name: str) -> str:
    """Create a filesystem-safe, traversal-proof slug for a voice profile name."""
    raw = (name or "").strip()
    cleaned = _SLUG_RE.sub("_", raw).strip("._-")
    if not cleaned:
        cleaned = "voice"
    return cleaned[:64]


def _measure_wav_ms(wav_path: Path) -> int:
    try:
        with wave.open(str(wav_path), "rb") as wf:
            frames = wf.getnframes()
            rate = wf.getframerate()
            if rate > 0:
                return max(1, int(round((frames / rate) * 1000)))
    except (wave.Error, OSError) as e:
        logger.debug("WAV duration read failed for %s: %s", wav_path, e)
    return 0


def _is_clean_24k_mono_wav(path: Path) -> bool:
    if path.suffix.lower() != ".wav":
        return False
    try:
        with wave.open(str(path), "rb") as wf:
            return wf.getnchannels() == 1 and wf.getsampwidth() == 2 and wf.getframerate() == 24000
    except Exception:
        return False


def _ensure_within_dir(root: Path, candidate: Path) -> Path:
    return ensure_within_dir(
        root,
        candidate,
        error_cls=VoiceProfileError,
        error_message="Invalid voice profile path",
    )


def list_voice_profiles(voices_dir: str | Path) -> list[VoiceProfile]:
    """List all valid voice profiles stored in ``voices_dir`` sorted by name."""
    root = Path(voices_dir)
    if not root.is_dir():
        return []
    profiles: list[VoiceProfile] = []
    for wav_fp in sorted(root.glob("*.wav")):
        slug = wav_fp.stem
        meta_fp = root / f"{slug}.json"
        name = slug
        ref_text = ""
        lang = "ru"
        duration_ms = 0
        if meta_fp.is_file():
            try:
                data = json.loads(meta_fp.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    name = str(data.get("name") or slug).strip() or slug
                    ref_text = str(data.get("ref_text") or "").strip()
                    lang = str(data.get("lang") or "ru").strip().lower() or "ru"
                    duration_ms = int(data.get("duration_ms") or 0)
            except Exception as e:
                logger.debug("Failed to read voice profile metadata %s: %s", meta_fp, e)
        if duration_ms <= 0:
            duration_ms = _measure_wav_ms(wav_fp)
        profiles.append(
            VoiceProfile(
                slug=slug,
                name=name,
                wav_path=wav_fp,
                ref_text=ref_text,
                lang=lang,
                duration_ms=duration_ms,
            )
        )
    profiles.sort(key=lambda p: p.name.lower())
    return profiles


def load_voice_profile(voices_dir: str | Path, slug_or_name: str) -> VoiceProfile | None:
    """Find a voice profile by slug or display name (case-insensitive)."""
    key = (slug_or_name or "").strip()
    if not key:
        return None
    low = key.lower()
    for p in list_voice_profiles(voices_dir):
        if p.slug.lower() == low or p.name.lower() == low:
            return p
    return None


def save_voice_profile(
    voices_dir: str | Path,
    name: str,
    source_audio_path: str | Path,
    ref_text: str = "",
    *,
    lang: str = "ru",
    ffmpeg_bin: str = "",
) -> VoiceProfile:
    """Import and normalize a reference audio clip into a 24 kHz mono WAV voice profile."""
    clean_name = (name or "").strip()
    if not clean_name:
        raise VoiceProfileError("Voice profile name cannot be empty")
    src = Path(source_audio_path)
    if not src.is_file():
        raise VoiceProfileError(f"Reference audio file not found: {src}")

    root = Path(voices_dir)
    root.mkdir(parents=True, exist_ok=True)

    slug = slugify_voice_name(clean_name)
    dest_wav = _ensure_within_dir(root, root / f"{slug}.wav")
    dest_meta = _ensure_within_dir(root, root / f"{slug}.json")

    if _is_clean_24k_mono_wav(src):
        if src.resolve() != dest_wav:
            shutil.copy2(src, dest_wav)
    else:
        ff = ffmpeg_bin or shutil.which("ffmpeg") or ""
        if not ff:
            if src.suffix.lower() == ".wav":
                shutil.copy2(src, dest_wav)
            else:
                raise VoiceProfileError(
                    "ffmpeg is required to convert non-WAV reference audio to 24 kHz mono WAV"
                )
        else:
            tmp_wav = root / f".{slug}.tmp.wav"
            try:
                run_kwargs: dict = {
                    "stdin": subprocess.DEVNULL,
                    "capture_output": True,
                    "timeout": 60,
                    "check": False,
                }
                if os.name == "nt":
                    run_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                res = subprocess.run(
                    [
                        ff,
                        "-y",
                        "-i",
                        str(src),
                        "-ar",
                        "24000",
                        "-ac",
                        "1",
                        "-c:a",
                        "pcm_s16le",
                        str(tmp_wav),
                    ],
                    **run_kwargs,
                )
                if res.returncode != 0 or not tmp_wav.is_file():
                    err = (res.stderr or b"").decode("utf-8", errors="replace").strip()
                    raise VoiceProfileError(f"ffmpeg failed to convert reference audio: {err}")
                atomic_replace(tmp_wav, dest_wav)
            finally:
                if tmp_wav.exists():
                    try:
                        tmp_wav.unlink()
                    except OSError:
                        pass

    dur_ms = _measure_wav_ms(dest_wav)
    meta = {
        "slug": slug,
        "name": clean_name,
        "ref_text": (ref_text or "").strip(),
        "lang": (lang or "ru").strip().lower() or "ru",
        "duration_ms": dur_ms,
    }
    tmp_meta = root / f".{slug}.tmp.json"
    tmp_meta.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    atomic_replace(tmp_meta, dest_meta)

    return VoiceProfile(
        slug=slug,
        name=clean_name,
        wav_path=dest_wav,
        ref_text=meta["ref_text"],
        lang=meta["lang"],
        duration_ms=dur_ms,
    )


def update_voice_profile_meta(
    voices_dir: str | Path,
    slug: str,
    *,
    name: str | None = None,
    ref_text: str | None = None,
    lang: str | None = None,
) -> VoiceProfile:
    """Update metadata (display name, transcript, language) of an existing voice profile."""
    root = Path(voices_dir)
    safe_slug = slugify_voice_name(slug)
    wav_fp = _ensure_within_dir(root, root / f"{safe_slug}.wav")
    meta_fp = _ensure_within_dir(root, root / f"{safe_slug}.json")
    if not wav_fp.is_file():
        raise VoiceProfileError(f"Voice profile not found: {slug!r}")

    existing = load_voice_profile(root, safe_slug)
    new_name = (name if name is not None else (existing.name if existing else safe_slug)).strip() or safe_slug
    new_ref = (ref_text if ref_text is not None else (existing.ref_text if existing else "")).strip()
    new_lang = (lang if lang is not None else (existing.lang if existing else "ru")).strip().lower() or "ru"
    dur_ms = _measure_wav_ms(wav_fp)

    meta = {
        "slug": safe_slug,
        "name": new_name,
        "ref_text": new_ref,
        "lang": new_lang,
        "duration_ms": dur_ms,
    }
    tmp_meta = root / f".{safe_slug}.tmp.json"
    tmp_meta.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    atomic_replace(tmp_meta, meta_fp)
    return VoiceProfile(
        slug=safe_slug,
        name=new_name,
        wav_path=wav_fp,
        ref_text=new_ref,
        lang=new_lang,
        duration_ms=dur_ms,
    )


def delete_voice_profile(voices_dir: str | Path, slug: str) -> bool:
    """Delete a stored voice profile (WAV and metadata JSON)."""
    root = Path(voices_dir)
    if not root.is_dir():
        return False
    safe_slug = slugify_voice_name(slug)
    wav_fp = _ensure_within_dir(root, root / f"{safe_slug}.wav")
    meta_fp = _ensure_within_dir(root, root / f"{safe_slug}.json")
    removed = False
    for fp in (wav_fp, meta_fp):
        if fp.is_file():
            fp.unlink()
            removed = True
    return removed


def encode_profile_wav_base64(profile: VoiceProfile, *, max_bytes: int = 16 * 1024 * 1024) -> str:
    """Read a voice profile WAV file and return its base64-encoded string."""
    if not profile.wav_path.is_file():
        raise VoiceProfileError(f"Reference WAV missing: {profile.wav_path}")
    raw = profile.wav_path.read_bytes()
    if len(raw) > max_bytes:
        raise VoiceProfileError("Reference WAV exceeds maximum allowed size (16 MB)")
    return base64.b64encode(raw).decode("ascii")
