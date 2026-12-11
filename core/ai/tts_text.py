"""Russian text normalization, RUAccent stress helpers, TTS chunking, and chapter selection.

Pure-Python headless module (zero PyQt6 imports) extracted from ``core/ai/tts.py``.
"""

from __future__ import annotations

import re
import threading
from typing import Any

from core.ai.tts_engines import TtsError, _tts_hook
from core.logger import get_logger

logger = get_logger("ai_tts")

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
        acc = _tts_hook("_get_ruaccent_instance", _get_ruaccent_instance)()
        if acc is not None:
            try:
                s = str(acc.process_all(s) or s)
            except Exception as e:
                logger.debug("RUAccent processing failed; keeping normalized text: %s", e)
    return s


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
