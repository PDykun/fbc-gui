"""Audio utilities, ffmpeg post-processing, cover resolution, resume cache, and M4B muxing.

Pure-Python headless module (zero PyQt6 imports) extracted from ``core/ai/tts.py``.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
import threading
import wave
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from core.ai.tts_engines import (
    AudiobookChapter,
    TtsError,
    _run_subprocess_cancellable,
    _tts_hook,
    find_ffprobe_binary,
)
from core.ai.tts_voices import VoiceProfile
from core.ai.xray import ChapterChunk
from core.fb2_processor import extract_cover_from_fb2
from core.fs_utils import atomic_replace
from core.logger import get_logger

logger = get_logger("ai_tts")


def make_silence_wav(path: Path, duration_ms: int = 300, sample_rate: int = 24000) -> Path:
    """Create a mono 16-bit PCM silence WAV file using stdlib ``wave``."""
    n_frames = max(1, int(round(sample_rate * (max(1, int(duration_ms)) / 1000.0))))
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(b"\x00\x00" * n_frames)
    return path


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
    probe = ffprobe_bin or _tts_hook("find_ffprobe_binary", find_ffprobe_binary)()
    if probe:
        try:
            run_kwargs: dict[str, Any] = {
                "stdin": subprocess.DEVNULL,
                "capture_output": True,
                "text": True,
                "timeout": 15,
                "check": False,
            }
            if os.name == "nt":
                run_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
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
                **run_kwargs,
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
        measure_fn = _tts_hook("measure_audio_duration_ms", measure_audio_duration_ms)
        dur_ms = measure_fn(chunk_path, ffprobe_bin=ffprobe_bin)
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
    run_subproc = _tts_hook("_run_subprocess_cancellable", _run_subprocess_cancellable)
    res = run_subproc(cmd, cancel_event=cancel_event)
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
    run_subproc = _tts_hook("_run_subprocess_cancellable", _run_subprocess_cancellable)
    res = run_subproc(merge_cmd, cancel_event=cancel_event)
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

    run_subproc = _tts_hook("_run_subprocess_cancellable", _run_subprocess_cancellable)
    try:
        res = run_subproc(_build_mux_cmd(eff_loudnorm), cancel_event=cancel_event, timeout=600.0)
        if (res.returncode != 0 or not tmp_out.is_file()) and eff_loudnorm:
            logger.warning("ffmpeg loudnorm failed (exit %s); retrying without loudnorm", res.returncode)
            res = run_subproc(_build_mux_cmd(False), cancel_event=cancel_event, timeout=600.0)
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
