"""Local TTS -> M4B audiobook exporter for FBC GUI (Module 10).

Pure-Python headless facade & audiobook orchestrator (zero PyQt6 imports)
delegating to focused submodules:

- ``core.ai.tts_text`` — Russian text normalization, RUAccent helpers, sentence chunking, chapter selection.
- ``core.ai.tts_engines`` — engine constants, data models, voice discovery, connection probing, chunk synthesis.
- ``core.ai.tts_audio`` — silence WAVs, duration probing, FFMETADATA1, ffmpeg post-processing, cover & resume cache, M4B muxing.
"""

from __future__ import annotations

import shutil
import tempfile
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from core.ai.client import fetch_ollama_model_info, fetch_ollama_models  # noqa: F401
from core.ai.http import AiCancelledError, ai_http_bytes  # noqa: F401
from core.ai.tts_audio import (
    _build_atempo_filter,  # noqa: F401
    _escape_concat_path,  # noqa: F401
    _escape_ffmetadata_val,  # noqa: F401
    _merge_chapter_wav,
    _mux_audiobook_m4b,
    _postprocess_chunk_audio,
    _prepare_audiobook_scripts_and_cache,
    _resolve_audiobook_cover,
    build_ffmetadata,
    make_silence_wav,
    measure_audio_duration_ms,
)
from core.ai.tts_engines import (
    _ENGINE_LABELS,  # noqa: F401
    DEFAULT_TTS_CHUNK_CHARS,
    DEFAULT_TTS_MODELS,
    DEFAULT_TTS_URLS,
    DEFAULT_TTS_VOICES,
    OPENAI_COMPAT_TTS_ENGINES,
    QWEN3_CUSTOMVOICE_SPEAKERS,  # noqa: F401
    TTS_BITRATES,
    TTS_ENGINES,
    TTS_MODES,
    AudiobookChapter,
    AudiobookProgress,
    AudiobookResult,
    TtsError,
    _allow_local,  # noqa: F401
    _extract_voice_names_from_json,  # noqa: F401
    _find_binary,  # noqa: F401
    _float_setting,  # noqa: F401
    _is_loopback_url,  # noqa: F401
    _is_setting_true,
    _run_subprocess_cancellable,  # noqa: F401
    fetch_tts_voices,
    find_ffmpeg_binary,
    find_ffprobe_binary,
    synthesize_text_chunk,
    test_tts_connection,
)
from core.ai.tts_text import (
    _get_ruaccent_instance,
    convert_plus_accents_to_combining,
    normalize_russian_text_for_tts,
    parse_chapter_selection,
    split_text_for_tts,
)
from core.ai.tts_voices import VoiceProfile, load_voice_profile
from core.ai.xray import ChapterChunk, extract_fb2_chapters
from core.fb2_processor import parse_metadata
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
        raise TtsError(
            "ffmpeg not found in PATH. Install ffmpeg (e.g. 'brew install ffmpeg' or 'winget install Gyan.FFmpeg')."
        )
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
                seg_exag = (
                    seg.exaggeration
                    if (eff_mode == "professional" and seg.exaggeration is not None)
                    else exaggeration
                )
                seg_cfg_w = (
                    seg.cfg_weight
                    if (eff_mode == "professional" and seg.cfg_weight is not None)
                    else cfg_weight
                )
                seg_voice = seg.voice_override if (eff_mode == "professional" and seg.voice_override) else voice
                seg_profile = (
                    _resolve_seg_profile(seg.profile_slug)
                    if (eff_mode == "professional" and seg.profile_slug)
                    else eff_profile
                )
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
